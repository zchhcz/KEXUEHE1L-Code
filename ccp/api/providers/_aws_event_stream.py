"""AWS event stream 二进制帧解析。对应原版 botocore 的 EventStream 解码。

Bedrock ``InvokeModelWithResponseStream`` 返回 AWS 事件流(二进制分帧),每帧::

    [4B total_len][4B headers_len][headers...][payload...][4B CRC32]

其中 ``chunk`` 事件的 payload(UTF-8 JSON)即 Anthropic Messages 流事件,
直接喂给现有 SSE 事件处理。算法见
https://docs.aws.amazon.com/transcribe/latest/dg/event-stream.html
"""

from __future__ import annotations

import struct
import zlib
from typing import Any

# header value type 码
_H_BOOL = 0
_H_BYTE = 1
_H_SHORT = 2
_H_INT = 3
_H_LONG = 4
_H_BYTEARRAY = 5
_H_STRING = 6
_H_TIMESTAMP = 7
_H_UUID = 8


class EventStreamError(Exception):
    """AWS 事件流解析错误(校验失败/截断/格式错误)。"""


def parse_frames(data: bytes | bytearray) -> list[dict]:
    """解析完整缓冲区为帧列表。每帧 dict::

        {headers: {name: value}, payload: bytes, event_type: str|None,
         message_type: str|None, content_type: str|None}
    """
    frames: list[dict] = []
    offset = 0
    while True:
        frame, next_offset = try_parse_frame(data, offset)
        if frame is None:
            break
        frames.append(frame)
        offset = next_offset
    return frames


def try_parse_frame(data: bytes | bytearray, offset: int) -> tuple[dict | None, int]:
    """从 offset 尝试解析一帧。返回 (frame|None, next_offset)。

    若数据不足以构成完整帧(截断)返回 (None, offset);CRC 校验失败抛 EventStreamError。
    供流式增量解析:循环调用直到返回 None,保留 offset 给下次累积。
    接受 bytes 或 bytearray(P10:避免 bedrock 流式解析每次 bytes(buffer) 全量拷贝)。
    """
    n = len(data)
    if offset + 12 > n:
        return None, offset
    total_len = struct.unpack_from(">I", data, offset)[0]
    if total_len < 16 or offset + total_len > n:
        # 帧未到齐
        return None, offset
    frame_bytes = data[offset : offset + total_len]
    expected_crc = struct.unpack_from(">I", frame_bytes, total_len - 4)[0]
    actual_crc = zlib.crc32(frame_bytes[: total_len - 4]) & 0xFFFFFFFF
    if expected_crc != actual_crc:
        raise EventStreamError(
            f"event stream CRC mismatch (expected {expected_crc:#x}, got {actual_crc:#x})"
        )
    headers_len = struct.unpack_from(">I", frame_bytes, 4)[0]
    headers = _parse_headers(frame_bytes[8 : 8 + headers_len])
    payload = frame_bytes[8 + headers_len : total_len - 4]
    return (
        {
            "headers": headers,
            "payload": payload,
            "event_type": headers.get(":event-type"),
            "message_type": headers.get(":message-type"),
            "content_type": headers.get(":content-type"),
        },
        offset + total_len,
    )


def _parse_headers(buf: bytes) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    i = 0
    n = len(buf)
    while i + 2 <= n:
        name_len = buf[i]
        i += 1
        if i + name_len > n:
            break
        name = buf[i : i + name_len].decode("ascii", errors="replace")
        i += name_len
        if i >= n:
            break
        value_type = buf[i]
        i += 1
        value, i = _read_value(buf, i, value_type)
        headers[name] = value
    return headers


def _read_value(buf: bytes, i: int, vtype: int) -> tuple[Any, int]:
    if vtype == _H_BOOL:
        return buf[i] != 0, i + 1
    if vtype == _H_BYTE:
        return buf[i], i + 1
    if vtype == _H_SHORT:
        return struct.unpack_from(">h", buf, i)[0], i + 2
    if vtype == _H_INT:
        return struct.unpack_from(">i", buf, i)[0], i + 4
    if vtype == _H_LONG:
        return struct.unpack_from(">q", buf, i)[0], i + 8
    if vtype in (_H_BYTEARRAY, _H_STRING):
        (blen,) = struct.unpack_from(">H", buf, i)
        i += 2
        raw = buf[i : i + blen]
        i += blen
        if vtype == _H_STRING:
            return raw.decode("utf-8", errors="replace"), i
        return raw, i
    if vtype == _H_TIMESTAMP:
        return struct.unpack_from(">q", buf, i)[0], i + 8
    if vtype == _H_UUID:
        return buf[i : i + 16].hex(), i + 16
    raise EventStreamError(f"unknown header value type {vtype}")


def frames_to_anthropic_events(data: bytes | bytearray) -> list[dict]:
    """把 Bedrock 事件流缓冲区解析为 Anthropic SSE 事件 dict 列表。

    ``chunk`` 事件 payload 是 Anthropic 事件 JSON;``error``/``exception`` 事件
    payload 是错误 JSON -> 转成 ``{"type":"error","error":{...}}``。
    """
    out: list[dict] = []
    for frame in parse_frames(data):
        ev = frame_to_anthropic_event(frame)
        if ev is not None:
            out.append(ev)
    return out


def frame_to_anthropic_event(frame: dict) -> dict | None:
    """单帧 -> Anthropic SSE 事件 dict(无法解析返回 None 跳过)。"""
    import json

    payload = frame.get("payload")
    if not payload:
        return None
    try:
        obj = json.loads(payload)
    except json.JSONDecodeError:
        return None  # 非 JSON payload(如纯二进制),跳过
    msg_type = frame.get("message_type")
    event_type = frame.get("event_type")
    if msg_type == "error" or event_type in ("exception", "error", "model-stream-error"):
        err = obj if isinstance(obj, dict) else {"message": str(obj)}
        return {
            "type": "error",
            "error": {
                "type": err.get("type", "api_error"),
                "status": err.get("status", 500),
                "message": err.get("message", str(payload)),
            },
        }
    return obj
