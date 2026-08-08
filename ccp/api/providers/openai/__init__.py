"""OpenAI provider 入口。对应原版 src/services/api/openai/index.ts(queryModelOpenAI)。

Chat Completions 路径(跳过 ChatGPT OAuth Responses/Codex 后端)。流式 POST chat/completions,
SSE 解析为 chunk -> adapt_openai_stream_to_anthropic -> Anthropic SSE 事件。
"""

from __future__ import annotations

from typing import Any, AsyncIterator

from ccp.api.errors import make_api_error_from_response
from ccp.api.providers._sse import iter_sse
from ccp.api.providers.openai.client import get_openai_client_config, build_headers
from ccp.api.providers.openai.convert_messages import anthropic_messages_to_openai
from ccp.api.providers.openai.convert_tools import (
    anthropic_tool_choice_to_openai,
    anthropic_tools_to_openai,
)
from ccp.api.providers.openai.model_mapping import resolve_openai_model
from ccp.api.providers.openai.request_body import (
    build_openai_request_body,
    is_openai_thinking_enabled,
    resolve_openai_max_tokens,
)
from ccp.api.providers.openai.stream_adapter import adapt_openai_stream_to_anthropic
from ccp.utils.model import get_max_output_tokens_upper_limit


async def query_model_openai(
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
    """OpenAI 流式查询,yield Anthropic SSE 事件。"""
    options = options or {}
    openai_model = resolve_openai_model(model)

    # 消息转换
    openai_messages = anthropic_messages_to_openai(api_messages, system_prompt)

    # 工具 schema(deferred 过滤,同 firstParty/gemini/grok/bedrock/vertex)
    from ccp.api.claude import build_tool_schemas

    tool_schemas = await build_tool_schemas(tools)
    openai_tools = anthropic_tools_to_openai(tool_schemas)
    tool_choice = anthropic_tool_choice_to_openai(options.get("tool_choice"))

    enable_thinking = is_openai_thinking_enabled(openai_model)
    upper_limit = get_max_output_tokens_upper_limit(model)
    max_tokens = resolve_openai_max_tokens(upper_limit, max_output_tokens_override)

    body = build_openai_request_body(
        model=openai_model,
        messages=openai_messages,
        tools=openai_tools,
        tool_choice=tool_choice,
        enable_thinking=enable_thinking,
        max_tokens=max_tokens,
        temperature_override=options.get("temperature"),
        prompt_cache_key=None,  # 官方 OpenAI prompt cache 路由键(暂未启用)
    )

    cfg = get_openai_client_config()
    headers = build_headers(cfg)
    url = cfg.chat_completions_url

    import httpx

    timeout = float(options.get("timeout", cfg.timeout_s))
    async with httpx.AsyncClient(timeout=timeout) as http:
        async with http.stream("POST", url, json=body, headers=headers) as resp:
            if resp.status_code != 200:
                raw = await resp.aread()
                raise make_api_error_from_response(resp.status_code, _safe_json(raw))
            # SSE -> chunk -> adapter
            chunk_iter = _stream_chunks(resp, done_terminator=True)
            async for event in adapt_openai_stream_to_anthropic(chunk_iter, openai_model):
                yield event


async def _stream_chunks(resp, *, done_terminator: bool) -> AsyncIterator[dict]:
    """SSE 流 -> OpenAI chunk dict(末尾 [DONE] 跳过)。"""
    async for payload in iter_sse(resp, done_terminator=done_terminator):
        if isinstance(payload, dict):
            # P6 修复:原仅放行 choices/usage,错误帧 {"error":{...}} 无此二键被丢弃,
            # 上游永远收不到错误。放行 error 帧
            if "choices" in payload or "usage" in payload:
                yield payload
            elif "error" in payload:
                yield {"type": "error", "error": payload["error"]}


def _safe_json(raw: bytes) -> dict:
    import json

    try:
        return json.loads(raw)
    except Exception:
        return {}
