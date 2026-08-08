"""Gemini provider 入口。对应原版 src/services/api/gemini/index.ts(queryModelGemini)。

流式 POST :streamGenerateContent?alt=sse,SSE 解析为 chunk -> adapt_gemini_stream_to_anthropic
-> Anthropic SSE 事件。工具走 deferred 过滤(同 firstParty)。
"""

from __future__ import annotations

from typing import Any, AsyncIterator

from ccp.api.errors import make_api_error_from_response
from ccp.api.providers._sse import iter_sse
from ccp.api.providers.gemini.client import get_gemini_client_config, build_headers
from ccp.api.providers.gemini.convert_messages import anthropic_messages_to_gemini
from ccp.api.providers.gemini.convert_tools import (
    anthropic_tool_choice_to_gemini,
    anthropic_tools_to_gemini,
)
from ccp.api.providers.gemini.model_mapping import resolve_gemini_model
from ccp.api.providers.gemini.stream_adapter import adapt_gemini_stream_to_anthropic


async def query_model_gemini(
    *,
    api_messages: list[dict],
    system_prompt: list[str],
    tools,
    model: str,
    thinking_config: Any,
    options: dict,
    max_output_tokens_override: int | None = None,
    enable_prompt_caching: bool = True,
    signal: Any = None,
) -> AsyncIterator:
    """Gemini 流式查询,yield Anthropic SSE 事件。"""
    from ccp.utils.model import get_max_output_tokens_for_model

    options = options or {}
    try:
        gemini_model = resolve_gemini_model(model)
    except RuntimeError as e:
        from ccp.api.providers import base as ev

        yield ev.ev_error(500, str(e))
        return

    # 消息 + system 转换
    converted = anthropic_messages_to_gemini(api_messages, system_prompt)
    body: dict[str, Any] = {"contents": converted["contents"]}
    if converted.get("systemInstruction"):
        body["systemInstruction"] = converted["systemInstruction"]

    # 工具(deferred 过滤)
    from ccp.api.claude import build_tool_schemas

    tool_schemas = await build_tool_schemas(tools)
    gemini_tools = anthropic_tools_to_gemini(tool_schemas)
    if gemini_tools:
        body["tools"] = gemini_tools
    tool_config = anthropic_tool_choice_to_gemini(options.get("tool_choice"))
    if tool_config:
        body["toolConfig"] = {"functionCallingConfig": tool_config}

    # generationConfig
    max_tokens = max_output_tokens_override or get_max_output_tokens_for_model(model)
    gen_config: dict[str, Any] = {"maxOutputTokens": max_tokens}
    temperature = options.get("temperature")
    if temperature is not None:
        gen_config["temperature"] = temperature
    # thinking(Gemini 2.5+ 支持 thinkingConfig.includeThoughts + thinkingBudget)
    thinking_cfg = _build_gemini_thinking_config(thinking_config)
    if thinking_cfg is not None:
        gen_config["thinkingConfig"] = thinking_cfg
    body["generationConfig"] = gen_config

    cfg = get_gemini_client_config()
    headers = build_headers(cfg)
    url = cfg.stream_url(gemini_model)

    import httpx

    timeout = float(options.get("timeout", cfg.timeout_s))
    async with httpx.AsyncClient(timeout=timeout) as http:
        async with http.stream("POST", url, json=body, headers=headers) as resp:
            if resp.status_code != 200:
                raw = await resp.aread()
                raise make_api_error_from_response(resp.status_code, _safe_json(raw))
            chunk_iter = iter_sse(resp, done_terminator=True)
            async for event in adapt_gemini_stream_to_anthropic(chunk_iter, gemini_model):
                yield event


def _thinking_enabled() -> bool:
    import os

    return not os.environ.get("KEXUEHE1L_DISABLE_THINKING") and not os.environ.get(
        "DISABLE_INTERLEAVED_THINKING"
    )


def _build_gemini_thinking_config(thinking_config: Any) -> dict | None:
    """从 Anthropic thinking_config 构造 Gemini thinkingConfig。

    P2 修复:原仅查 env var,忽略 per-request thinking_config 参数且不传 thinkingBudget。
    - type=disabled -> None(不启用,即便 env 未禁)
    - type=enabled -> {includeThoughts:True, thinkingBudget:budget}(若有 budget_tokens)
    - None/其他 -> 回退 env var 检查(原行为,无 budget)
    """
    import os

    if isinstance(thinking_config, dict):
        ttype = thinking_config.get("type")
        if ttype == "disabled":
            return None
        if ttype == "enabled":
            cfg: dict = {"includeThoughts": True}
            budget = thinking_config.get("budget_tokens")
            if isinstance(budget, int) and budget > 0:
                cfg["thinkingBudget"] = budget
            return cfg
    # 回退:env var 未禁用则启用(无 budget)
    if not os.environ.get("KEXUEHE1L_DISABLE_THINKING") and not os.environ.get(
        "DISABLE_INTERLEAVED_THINKING"
    ):
        return {"includeThoughts": True}
    return None


def _safe_json(raw: bytes) -> dict:
    import json

    try:
        return json.loads(raw)
    except Exception:
        return {}
