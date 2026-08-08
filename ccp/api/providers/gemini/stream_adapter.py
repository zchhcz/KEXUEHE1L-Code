"""Gemini 流 -> Anthropic SSE 事件。对应 @ant/model-provider/providers/gemini/streamAdapter.ts。

- functionCall -> tool_use 块(start + signature_delta + input_json_delta + stop)
- thought:true 的 text -> thinking 块;普通 text -> text 块
- thoughtSignature -> signature_delta
- usageMetadata -> usage(promptTokenCount/candidatesTokenCount+thoughtsTokenCount/cachedContentTokenCount)
- finishReason -> message_delta(stop_reason) + message_stop
"""

from __future__ import annotations

import json
import uuid
from typing import Any, AsyncIterator


def _msg_id() -> str:
    return "msg_" + uuid.uuid4().hex[:24]


def _tool_id() -> str:
    return "toolu_" + uuid.uuid4().hex[:24]


async def adapt_gemini_stream_to_anthropic(
    chunks: AsyncIterator[dict], model: str
) -> AsyncIterator:
    """Gemini chunk 流 -> Anthropic SSE 事件。"""
    message_id = _msg_id()
    started = False
    stopped = False
    next_index = 0
    open_block: dict | None = None  # {index, type: 'text'|'thinking'}
    saw_tool_use = False
    finish_reason: str | None = None
    input_tokens = 0
    output_tokens = 0
    cached_read_tokens = 0

    async for chunk in chunks:
        usage = chunk.get("usageMetadata")
        if usage:
            # P9 修复:原 `get(k) or default` 在值为 0 时回退默认,丢失合法 0
            _pt = usage.get("promptTokenCount")
            if _pt is not None:
                input_tokens = _pt
            _ct = usage.get("candidatesTokenCount")
            _tt = usage.get("thoughtsTokenCount")
            output_tokens = (_ct or 0) + (_tt or 0)
            _cc = usage.get("cachedContentTokenCount")
            if _cc is not None:
                cached_read_tokens = _cc

        if not started:
            started = True
            yield {
                "type": "message_start",
                "message": {
                    "id": message_id, "type": "message", "role": "assistant",
                    "content": [], "model": model, "stop_reason": None, "stop_sequence": None,
                    "usage": {
                        "input_tokens": input_tokens, "output_tokens": 0,
                        "cache_creation_input_tokens": 0, "cache_read_input_tokens": cached_read_tokens,
                    },
                },
            }

        candidate = (chunk.get("candidates") or [None])[0] or {}
        parts = (candidate.get("content") or {}).get("parts") or []

        for part in parts:
            if part.get("functionCall"):
                if open_block:
                    yield {"type": "content_block_stop", "index": open_block["index"]}
                    open_block = None
                saw_tool_use = True
                tool_index = next_index
                next_index += 1
                tool_id = _tool_id()
                fc = part["functionCall"]
                yield {
                    "type": "content_block_start", "index": tool_index,
                    "content_block": {"type": "tool_use", "id": tool_id, "name": fc.get("name", ""), "input": {}},
                }
                if part.get("thoughtSignature"):
                    yield {
                        "type": "content_block_delta", "index": tool_index,
                        "delta": {"type": "signature_delta", "signature": part["thoughtSignature"]},
                    }
                args = fc.get("args")
                if isinstance(args, dict) and args:
                    yield {
                        "type": "content_block_delta", "index": tool_index,
                        "delta": {"type": "input_json_delta", "partial_json": json.dumps(args, ensure_ascii=False)},
                    }
                yield {"type": "content_block_stop", "index": tool_index}
                continue

            text_like = _text_like_type(part)
            if text_like:
                if not open_block or open_block["type"] != text_like:
                    if open_block:
                        yield {"type": "content_block_stop", "index": open_block["index"]}
                    open_block = {"index": next_index, "type": text_like}
                    next_index += 1
                    yield {
                        "type": "content_block_start", "index": open_block["index"],
                        "content_block": (
                            {"type": "thinking", "thinking": "", "signature": ""}
                            if text_like == "thinking" else {"type": "text", "text": ""}
                        ),
                    }
                if part.get("text"):
                    yield {
                        "type": "content_block_delta", "index": open_block["index"],
                        "delta": (
                            {"type": "thinking_delta", "thinking": part["text"]}
                            if text_like == "thinking" else {"type": "text_delta", "text": part["text"]}
                        ),
                    }
                if part.get("thoughtSignature"):
                    yield {
                        "type": "content_block_delta", "index": open_block["index"],
                        "delta": {"type": "signature_delta", "signature": part["thoughtSignature"]},
                    }
                continue

            if part.get("thoughtSignature") and open_block:
                yield {
                    "type": "content_block_delta", "index": open_block["index"],
                    "delta": {"type": "signature_delta", "signature": part["thoughtSignature"]},
                }

        if candidate.get("finishReason"):
            finish_reason = candidate["finishReason"]

    if not started:
        return

    if open_block:
        yield {"type": "content_block_stop", "index": open_block["index"]}

    if not stopped:
        yield {
            "type": "message_delta",
            "delta": {"stop_reason": _map_finish_reason(finish_reason, saw_tool_use), "stop_sequence": None},
            "usage": {
                "input_tokens": input_tokens, "output_tokens": output_tokens,
                "cache_creation_input_tokens": 0, "cache_read_input_tokens": cached_read_tokens,
            },
        }
        yield {"type": "message_stop"}
        stopped = True


def _text_like_type(part: dict) -> str | None:
    if not isinstance(part.get("text"), str):
        return None
    return "thinking" if part.get("thought") else "text"


def _map_finish_reason(reason: str | None, saw_tool_use: bool) -> str:
    if reason == "MAX_TOKENS":
        return "max_tokens"
    # STOP / FINISH_REASON_UNSPECIFIED / SAFETY / RECITATION / ... 默认
    return "tool_use" if saw_tool_use else "end_turn"
