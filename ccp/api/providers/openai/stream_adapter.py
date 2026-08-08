"""OpenAI 流 -> Anthropic SSE 事件。对应 @ant/model-provider/shared/openaiStreamAdapter.ts。

状态机把 OpenAI chat completion chunk 流翻译为 Anthropic BetaRawMessageStreamEvent:
- 首块 -> message_start
- delta.reasoning_content -> thinking block(start/delta/stop)
- delta.content -> text block
- delta.tool_calls(index 累积) -> tool_use block + input_json_delta
- finish_reason -> 关所有块 + message_delta(stop_reason+usage) + message_stop

usage 在末块聚合(部分端点 finish 后才发 usage),故四字段在 message_delta 而非 message_start。
"""

from __future__ import annotations

import uuid
from typing import Any, AsyncIterator

from ccp.api.providers.openai.usage import normalize_openai_usage


def _msg_id() -> str:
    return "msg_" + uuid.uuid4().hex[:24]


async def adapt_openai_stream_to_anthropic(
    chunks: AsyncIterator[dict],
    model: str,
    *,
    include_cache_write_tokens: bool = False,
) -> AsyncIterator:
    """OpenAI chunk 流 -> Anthropic SSE 事件。"""
    message_id = _msg_id()
    started = False
    current_index = -1

    # tool_calls index -> {content_index, id, name, arguments}
    tool_blocks: dict[int, dict] = {}
    thinking_open = False
    text_open = False
    open_indices: set[int] = set()

    raw_input_tokens = 0
    output_tokens = 0
    raw_cache_read = 0
    raw_cache_write = 0
    usage = normalize_openai_usage(total_input_tokens=0, output_tokens=0)

    pending_finish: str | None = None
    pending_has_tool_calls = False

    async for chunk in chunks:
        choices = chunk.get("choices") or []
        choice = choices[0] if choices else None
        delta = choice.get("delta") if choice else None

        # 聚合 usage(任意块都可能带)
        chunk_usage = chunk.get("usage")
        if chunk_usage:
            # P9 修复:原 `get(k, default) or default` 在值为 0 时回退默认,丢失合法 0
            pt = chunk_usage.get("prompt_tokens")
            if pt is not None:
                raw_input_tokens = pt
            ct = chunk_usage.get("completion_tokens")
            if ct is not None:
                output_tokens = ct
            details = chunk_usage.get("prompt_tokens_details") or {}
            if isinstance(details, dict) and isinstance(details.get("cached_tokens"), int):
                raw_cache_read = details["cached_tokens"]
            if include_cache_write_tokens and isinstance(details, dict) and isinstance(
                details.get("cache_write_tokens"), int
            ):
                raw_cache_write = details["cache_write_tokens"]
            elif not include_cache_write_tokens:
                raw_cache_write = 0
            usage = normalize_openai_usage(
                total_input_tokens=raw_input_tokens,
                output_tokens=output_tokens,
                cache_read_tokens=raw_cache_read,
                cache_write_tokens=raw_cache_write,
            )

        # 首块发 message_start
        if not started:
            started = True
            start_usage = {**usage, "output_tokens": 0}
            yield {
                "type": "message_start",
                "message": {
                    "id": message_id, "type": "message", "role": "assistant",
                    "content": [], "model": model, "stop_reason": None,
                    "stop_sequence": None, "usage": start_usage,
                },
            }

        if delta is None:
            continue

        # reasoning_content -> thinking 块(空串也开块,DeepSeek v4 需回传)
        reasoning = delta.get("reasoning_content")
        if reasoning is not None:
            if not thinking_open:
                current_index += 1
                thinking_open = True
                open_indices.add(current_index)
                yield {
                    "type": "content_block_start", "index": current_index,
                    "content_block": {"type": "thinking", "thinking": "", "signature": ""},
                }
            if reasoning != "":
                yield {
                    "type": "content_block_delta", "index": current_index,
                    "delta": {"type": "thinking_delta", "thinking": reasoning},
                }

        # text content
        content = delta.get("content")
        if content is not None and content != "":
            if not text_open:
                if thinking_open:
                    yield {"type": "content_block_stop", "index": current_index}
                    open_indices.discard(current_index)
                    thinking_open = False
                current_index += 1
                text_open = True
                open_indices.add(current_index)
                yield {
                    "type": "content_block_start", "index": current_index,
                    "content_block": {"type": "text", "text": ""},
                }
            yield {
                "type": "content_block_delta", "index": current_index,
                "delta": {"type": "text_delta", "text": content},
            }

        # tool_calls(index 累积)
        tool_calls = delta.get("tool_calls")
        if tool_calls:
            for tc in tool_calls:
                tc_index = tc.get("index", 0)
                if tc_index not in tool_blocks:
                    # 关 thinking / text
                    if thinking_open:
                        yield {"type": "content_block_stop", "index": current_index}
                        open_indices.discard(current_index)
                        thinking_open = False
                    if text_open:
                        yield {"type": "content_block_stop", "index": current_index}
                        open_indices.discard(current_index)
                        text_open = False
                    current_index += 1
                    tool_id = tc.get("id") or ("toolu_" + uuid.uuid4().hex[:24])
                    fn = tc.get("function") or {}
                    tool_name = fn.get("name", "")
                    tool_blocks[tc_index] = {
                        "content_index": current_index, "id": tool_id,
                        "name": tool_name, "arguments": "",
                    }
                    open_indices.add(current_index)
                    yield {
                        "type": "content_block_start", "index": current_index,
                        "content_block": {"type": "tool_use", "id": tool_id, "name": tool_name, "input": {}},
                    }
                block = tool_blocks[tc_index]
                fn = tc.get("function") or {}
                arg_fragment = fn.get("arguments")
                if arg_fragment:
                    block["arguments"] += arg_fragment
                    yield {
                        "type": "content_block_delta", "index": block["content_index"],
                        "delta": {"type": "input_json_delta", "partial_json": arg_fragment},
                    }

        # finish
        finish_reason = choice.get("finish_reason") if choice else None
        if finish_reason:
            if thinking_open:
                yield {"type": "content_block_stop", "index": current_index}
                open_indices.discard(current_index)
                thinking_open = False
            if text_open:
                yield {"type": "content_block_stop", "index": current_index}
                open_indices.discard(current_index)
                text_open = False
            for block in tool_blocks.values():
                if block["content_index"] in open_indices:
                    yield {"type": "content_block_stop", "index": block["content_index"]}
                    open_indices.discard(block["content_index"])
            pending_finish = finish_reason
            pending_has_tool_calls = len(tool_blocks) > 0

    # 兜底:关剩余开块
    for idx in sorted(open_indices):
        yield {"type": "content_block_stop", "index": idx}

    if pending_finish is not None:
        stop_reason = (
            "max_tokens" if pending_finish == "length"
            else ("tool_use" if pending_has_tool_calls else _map_finish_reason(pending_finish))
        )
        yield {
            "type": "message_delta",
            "delta": {"stop_reason": stop_reason, "stop_sequence": None},
            "usage": usage,
        }
        yield {"type": "message_stop"}


def _map_finish_reason(reason: str) -> str:
    """OpenAI finish_reason -> Anthropic stop_reason。"""
    if reason == "stop":
        return "end_turn"
    if reason == "tool_calls":
        return "tool_use"
    if reason == "length":
        return "max_tokens"
    if reason == "content_filter":
        return "end_turn"
    return "end_turn"
