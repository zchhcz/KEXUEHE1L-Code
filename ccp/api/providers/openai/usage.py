"""OpenAI usage 归一化。对应原版 @ant/model-provider/shared/openaiUsage.ts。

OpenAI 的 prompt_tokens / completion_tokens / *_details.*_tokens_tokens 转成 Anthropic
disjoint 四字段(input/output/cache_creation/cache_read)。cache reads 优先于 cache creation。
"""

from __future__ import annotations

from typing import Any


def normalize_openai_usage(
    *,
    total_input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int | None = None,
    cache_write_tokens: int | None = None,
) -> dict:
    """OpenAI 总输入 -> Anthropic 不相交四字段 usage。"""
    total_input = max(0, total_input_tokens)
    cache_read = min(max(0, cache_read_tokens or 0), total_input)
    remaining_after_read = max(0, total_input - cache_read)
    cache_creation = min(max(0, cache_write_tokens or 0), remaining_after_read)
    return {
        "input_tokens": max(0, remaining_after_read - cache_creation),
        "output_tokens": max(0, output_tokens),
        "cache_creation_input_tokens": cache_creation,
        "cache_read_input_tokens": cache_read,
    }


def usage_from_openai_chunk(usage: dict | None) -> dict | None:
    """从 OpenAI chunk 的 usage 字段(末块)抽 Anthropic usage。"""
    if not usage:
        return None
    prompt_tokens = usage.get("prompt_tokens", 0) or 0
    completion_tokens = usage.get("completion_tokens", 0) or 0
    prompt_details = usage.get("prompt_tokens_details") or {}
    completion_details = usage.get("completion_tokens_details") or {}
    # OpenAI 把缓存读写在 prompt_tokens_details.cached_tokens
    cached = prompt_details.get("cached_tokens")
    return normalize_openai_usage(
        total_input_tokens=prompt_tokens,
        output_tokens=completion_tokens,
        cache_read_tokens=cached,
        cache_write_tokens=None,
    )
