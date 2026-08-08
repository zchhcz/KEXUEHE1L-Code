"""OpenAI 请求体构造 + thinking/max_tokens 解析。对应 src/services/api/openai/requestBody.ts。"""

from __future__ import annotations

import os
from typing import Any


def _is_truthy(val: str | None) -> bool:
    return (val or "").lower() in ("1", "true", "yes", "on")


def _is_defined_falsy(val: str | None) -> bool:
    return val is not None and (val == "" or val.lower() in ("0", "false", "no", "off"))


def is_openai_thinking_enabled(model: str) -> bool:
    """是否开启 thinking 模式(DeepSeek/MiMo 自动,Grok 排除)。

    OPENAI_ENABLE_THINKING=0 显式关(覆盖自动检测);=1 显式开;否则按模型名自动。
    """
    if _is_defined_falsy(os.environ.get("OPENAI_ENABLE_THINKING")):
        return False
    if _is_truthy(os.environ.get("OPENAI_ENABLE_THINKING")):
        return True
    m = model.lower()
    return "deepseek" in m or "mimo" in m


def resolve_openai_max_tokens(upper_limit: int, max_output_tokens_override: int | None = None) -> int:
    """max_tokens 优先级:override > OPENAI_MAX_TOKENS > KEXUEHE1L_MAX_OUTPUT_TOKENS > upperLimit。"""
    if max_output_tokens_override is not None:
        return max_output_tokens_override
    for env_name in ("OPENAI_MAX_TOKENS", "KEXUEHE1L_MAX_OUTPUT_TOKENS"):
        raw = os.environ.get(env_name)
        if raw:
            try:
                return int(raw)
            except ValueError:
                continue
    return upper_limit


def build_openai_request_body(
    *,
    model: str,
    messages: list[dict],
    tools: list[dict],
    tool_choice: Any,
    enable_thinking: bool,
    max_tokens: int,
    temperature_override: float | None = None,
    prompt_cache_key: str | None = None,
) -> dict:
    """构造 chat.completions.create 请求体。thinking 三格式同时发(各端点取所需)。"""
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if prompt_cache_key:
        body["prompt_cache_key"] = prompt_cache_key
    if tools:
        body["tools"] = tools
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
    if enable_thinking:
        # 官方 DeepSeek / 自托管 DeepSeek-V3.2 / MiMo 三格式
        body["thinking"] = {"type": "enabled"}
        body["enable_thinking"] = True
        body["chat_template_kwargs"] = {"thinking": True, "enable_thinking": True}
    elif temperature_override is not None:
        # thinking 关时才发 temperature
        body["temperature"] = temperature_override
    return body
