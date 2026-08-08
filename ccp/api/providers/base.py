"""Provider 适配器共享原语。

Anthropic SSE 事件工厂 -- 各 provider 的 stream adapter 把自家流增量翻译成这些事件,
``query.py._stream_turn`` 只消费这套事件,故 provider 与上层解耦。事件 shape 严格对应
原版 SDK ``BetaRawMessageStreamEvent``。

usage dict 统一四字段:input_tokens / output_tokens / cache_creation_input_tokens /
cache_read_input_tokens(非 firstParty provider 后两者常为 0,见 plan.md「Provider 代价」)。
"""

from __future__ import annotations

from typing import Any


# ----------------------------------------------------------------------------
# Anthropic SSE 事件工厂
# ----------------------------------------------------------------------------
def ev_message_start(message_id: str | None, model: str, usage: dict | None = None) -> dict:
    return {
        "type": "message_start",
        "message": {
            "id": message_id,
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [],
            "stop_reason": None,
            "usage": usage or _empty_usage(),
        },
    }


def ev_content_block_start(index: int, block: dict) -> dict:
    return {
        "type": "content_block_start",
        "index": index,
        "content_block": block,
    }


def ev_content_block_delta(index: int, delta: dict) -> dict:
    return {
        "type": "content_block_delta",
        "index": index,
        "delta": delta,
    }


def ev_text_delta(index: int, text: str) -> dict:
    return ev_content_block_delta(index, {"type": "text_delta", "text": text})


def ev_input_json_delta(index: int, partial_json: str) -> dict:
    return ev_content_block_delta(index, {"type": "input_json_delta", "partial_json": partial_json})


def ev_thinking_delta(index: int, thinking: str) -> dict:
    return ev_content_block_delta(index, {"type": "thinking_delta", "thinking": thinking})


def ev_signature_delta(index: int, signature: str) -> dict:
    return ev_content_block_delta(index, {"type": "signature_delta", "signature": signature})


def ev_content_block_stop(index: int) -> dict:
    return {"type": "content_block_stop", "index": index}


def ev_message_delta(stop_reason: str | None, usage: dict | None = None) -> dict:
    return {
        "type": "message_delta",
        "delta": {"stop_reason": stop_reason, "stop_sequence": None},
        "usage": usage or _empty_usage(),
    }


def ev_message_stop() -> dict:
    return {"type": "message_stop"}


def ev_ping() -> dict:
    return {"type": "ping"}


def ev_error(status: int, message: str, error_type: str = "api_error") -> dict:
    return {
        "type": "error",
        "error": {"type": error_type, "status": status, "message": message},
    }


# ----------------------------------------------------------------------------
# 内容块工厂(供 content_block_start 的 content_block 字段)
# ----------------------------------------------------------------------------
def text_block_start() -> dict:
    return {"type": "text", "text": ""}


def tool_use_block_start(tool_id: str, name: str) -> dict:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": {}}


def thinking_block_start() -> dict:
    return {"type": "thinking", "thinking": "", "signature": ""}


# ----------------------------------------------------------------------------
# usage 工具
# ----------------------------------------------------------------------------
def _empty_usage() -> dict:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }


def make_usage(
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_creation_input_tokens: int = 0,
    cache_read_input_tokens: int = 0,
) -> dict:
    return {
        "input_tokens": int(input_tokens or 0),
        "output_tokens": int(output_tokens or 0),
        "cache_creation_input_tokens": int(cache_creation_input_tokens or 0),
        "cache_read_input_tokens": int(cache_read_input_tokens or 0),
    }


def gen_tool_call_id(prefix: str = "toolu_") -> str:
    """生成 OpenAI/Gemini 缺失 tool_use id 时的兜底 id(对应原版 toolUseId 生成)。"""
    import uuid as _u

    return prefix + _u.uuid4().hex[:24]
