"""Grok provider 入口。对应原版 src/services/api/grok/index.ts(queryModelGrok)。

OpenAI 兼容 API,复用 OpenAI 的消息/工具转换与流适配器。差异:
- 客户端(GROK_API_KEY / XAI_API_KEY,默认 https://api.x.ai/v1)
- 模型映射(resolveGrokModel)
- 请求体:无 max_tokens、无 thinking 参数(Grok reasoning 模型自动推理)
- 工具走 deferred 过滤(同 firstParty)
"""

from __future__ import annotations

from typing import Any, AsyncIterator

from ccp.api.errors import make_api_error_from_response
from ccp.api.providers._sse import iter_sse
from ccp.api.providers.grok.client import get_grok_client_config, build_headers
from ccp.api.providers.grok.model_mapping import resolve_grok_model
from ccp.api.providers.openai.convert_messages import anthropic_messages_to_openai
from ccp.api.providers.openai.convert_tools import (
    anthropic_tool_choice_to_openai,
    anthropic_tools_to_openai,
)
from ccp.api.providers.openai.stream_adapter import adapt_openai_stream_to_anthropic


async def query_model_grok(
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
    """Grok 流式查询,yield Anthropic SSE 事件。"""
    options = options or {}
    grok_model = resolve_grok_model(model)

    openai_messages = anthropic_messages_to_openai(api_messages, system_prompt)

    # 工具 schema(deferred 过滤,同 firstParty 路径)
    from ccp.api.claude import build_tool_schemas

    tool_schemas = await build_tool_schemas(tools)
    openai_tools = anthropic_tools_to_openai(tool_schemas)
    tool_choice = anthropic_tool_choice_to_openai(options.get("tool_choice"))

    # Grok 请求体:无 max_tokens / 无 thinking 参数
    body: dict[str, Any] = {
        "model": grok_model,
        "messages": openai_messages,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if openai_tools:
        body["tools"] = openai_tools
        if tool_choice is not None:
            body["tool_choice"] = tool_choice
    temperature = options.get("temperature")
    if temperature is not None:
        body["temperature"] = temperature

    cfg = get_grok_client_config()
    headers = build_headers(cfg)
    url = cfg.chat_completions_url

    import httpx

    timeout = float(options.get("timeout", cfg.timeout_s))
    async with httpx.AsyncClient(timeout=timeout) as http:
        async with http.stream("POST", url, json=body, headers=headers) as resp:
            if resp.status_code != 200:
                raw = await resp.aread()
                raise make_api_error_from_response(resp.status_code, _safe_json(raw))
            chunk_iter = _stream_chunks(resp)
            async for event in adapt_openai_stream_to_anthropic(chunk_iter, grok_model):
                yield event


async def _stream_chunks(resp) -> AsyncIterator[dict]:
    async for payload in iter_sse(resp, done_terminator=True):
        if isinstance(payload, dict) and ("choices" in payload or "usage" in payload):
            yield payload


def _safe_json(raw: bytes) -> dict:
    import json

    try:
        return json.loads(raw)
    except Exception:
        return {}
