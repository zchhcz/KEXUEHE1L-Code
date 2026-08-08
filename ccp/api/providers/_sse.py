"""共享 SSE 帧解析。

从原版两类 SSE 流抽象:
- Anthropic / Vertex ``streamRawPredict`` 解包后:``event: <type>`` + ``data: <json>`` 两行式
- OpenAI / Grok / Gemini(``alt=sse``):仅 ``data: <json>`` 行,末尾可能 ``data: [DONE]``

``iter_sse(resp, *, done_terminator=False)`` 统一 yield 已解析的 JSON dict;无 JSON 的帧回退
``{"type": <event|null, "raw": <text>}``。``done_terminator=True`` 时遇到 ``[DONE]`` 跳过并结束。
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator


async def iter_sse(resp: Any, *, done_terminator: bool = False) -> AsyncIterator[dict]:
    """解析 SSE 流为事件 dict。

    resp: httpx 流式响应(支持 ``aiter_lines()``)
    done_terminator: OpenAI/Grok 末尾发 ``data: [DONE]``,置 True 则跳过该帧并结束。
    """
    event_type: str | None = None
    data_lines: list[str] = []

    async for line in resp.aiter_lines():
        if line == "":
            # 事件边界 -> flush
            if data_lines:
                payload = _parse_frame(data_lines, event_type)
                if done_terminator and _is_done(payload):
                    return
                yield payload
            event_type = None
            data_lines = []
            continue
        if line.startswith("event:"):
            event_type = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].strip())
        # 忽略注释(: 开头)与其他行

    # 流末尾残留
    if data_lines:
        payload = _parse_frame(data_lines, event_type)
        if not (done_terminator and _is_done(payload)):
            yield payload


def _parse_frame(data_lines: list[str], event_type: str | None) -> dict:
    data_str = "\n".join(data_lines)
    try:
        payload = json.loads(data_str)
        if not isinstance(payload, dict):
            payload = {"type": event_type or "raw", "raw": payload}
    except json.JSONDecodeError:
        payload = {"type": event_type or "raw", "raw": data_str}
    if event_type and "type" not in payload:
        payload["type"] = event_type
    return payload


def _is_done(payload: dict) -> bool:
    raw = payload.get("raw")
    return raw == "[DONE]" or payload.get("type") == "[DONE]"
