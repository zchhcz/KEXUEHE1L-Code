"""API 流式请求核心。对应原版 src/services/api/claude.ts 的 queryModelWithStreaming / queryModel。

职责:
- 把内部 Message 列表归一化为 API messages(normalize_messages_for_api)
- 把 system prompt 字符串数组组装成带 cache_control 的 system blocks(build_system_prompt_blocks)
- 把 Tool 列表转成 API tool schemas
- 合并 betas(anthropic-beta 头)
- 流式 POST /v1messages,解析 SSE 为 StreamEvent 序列 yield
"""

from __future__ import annotations

import json
from typing import Any, AsyncIterator

from ccp.Tool import Tool, Tools, ToolUseContext
from ccp.api.client import AnthropicClientConfig, build_request_headers, messages_url
from ccp.api.errors import APIError
# 注:with_retry.stream_messages_with_retry / non_streaming_request 为原版 withRetry.ts
# 的忠实移植,但 firstParty 路径用内联重试(_query_anthropic 的 while True + N2 硬上限)
# 以与 _iter_sse 的流式事件解析紧耦合;这两个函数当前未接入(N3),保留作基础设施。
from ccp.api.providers import OPENAI, GROK, GEMINI, BEDROCK, VERTEX
from ccp.api.providers._sse import iter_sse
from ccp.constants.prompts import SYSTEM_PROMPT_DYNAMIC_BOUNDARY
from ccp.session.messages import (
    Message,
    ThinkingBlock,
    ToolUseBlock,
    Usage,
    text_block,
)
from ccp.utils.model import (
    get_api_provider,
    get_max_output_tokens_for_model,
    get_max_output_tokens_upper_limit,
)

# ============================================================================
# Betas  (对应原版 src/constants/betas.ts)
# ============================================================================
CLAUDE_CODE_BETA_HEADER = "claude-code-20250219"
INTERLEAVED_THINKING_BETA_HEADER = "interleaved-thinking-2025-05-14"
CONTEXT_1M_BETA_HEADER = "context-1m-2025-08-07"
FINE_GRAINED_TOOL_BETA_HEADER = "fine-grained-tool-streaming-2025-05-14"
TOKEN_EFFICIENT_TOOLS_BETA_HEADER = "token-efficient-tools-2025-02-19"


def get_model_betas(model: str, *, is_agentic_query: bool = True) -> list[str]:
    """合并 betas。对应原版 getMergedBetas。"""
    betas = [CLAUDE_CODE_BETA_HEADER]
    # interleaved thinking(交错思维+工具)
    if _thinking_enabled():
        betas.append(INTERLEAVED_THINKING_BETA_HEADER)
    return betas


def _thinking_enabled() -> bool:
    import os

    return not os.environ.get("KEXUEHE1L_DISABLE_THINKING") and not os.environ.get(
        "DISABLE_INTERLEAVED_THINKING"
    )


# ============================================================================
# System prompt blocks  (对应原版 buildSystemPromptBlocks + splitSysPromptPrefix)
# ============================================================================
def build_system_prompt_blocks(
    system_prompt: list[str], enable_prompt_caching: bool = True
) -> list[dict]:
    """把 system prompt 字符串数组转成带 cache_control 的 TextBlockParam 列表。

    静态区(分界标记之前)整体可缓存;在静态区末尾与动态区末尾打 cache_control: ephemeral。
    对应原版 buildSystemPromptBlocks 的分块 + 缓存标记。
    """
    if not system_prompt:
        return []

    # 找到动态区分界
    boundary_idx = -1
    for i, s in enumerate(system_prompt):
        if s == SYSTEM_PROMPT_DYNAMIC_BOUNDARY:
            boundary_idx = i
            break

    if boundary_idx == -1:
        # 无分界:整体一块,末尾打缓存
        blocks = [text_block(s) for s in system_prompt if s]
    else:
        static_parts = [s for s in system_prompt[:boundary_idx] if s]
        dynamic_parts = [s for s in system_prompt[boundary_idx + 1 :] if s]
        blocks = [text_block(s) for s in static_parts]
        # 静态区末尾打 cache_control(可跨会话缓存)
        if blocks and enable_prompt_caching:
            blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
        blocks.extend(text_block(s) for s in dynamic_parts)

    # 最后一块也打缓存(整个前缀缓存命中)
    if blocks and enable_prompt_caching and "cache_control" not in blocks[-1]:
        blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
    return blocks


# ============================================================================
# Tool schemas  (对应原版 getToolSchemas)
# ============================================================================
async def build_tool_schemas(tools: Tools) -> list[dict]:
    """把 Tool 列表转成 API tool 定义数组。

    当 SearchExtraTools 启用(默认)时,deferred 工具(非 CORE_TOOLS 且
    非 always_load)不进 schema —— 模型经 SearchExtraTools 发现后再用
    ExecuteExtraTool 调用。对应原版 getToolSchemas 的 deferral 过滤。
    """
    from ccp.services.search_extra_tools import (
        is_deferred_tool,
        is_search_extra_tools_enabled,
    )

    search_enabled = is_search_extra_tools_enabled()
    schemas: list[dict] = []
    for tool in tools:
        if not tool.is_enabled():
            continue
        # 搜索启用时排除 deferred 工具(保留 SearchExtraTools/ExecuteExtraTool 自身)
        if search_enabled and is_deferred_tool(tool):
            continue
        try:
            desc = await tool.description({}, {"isNonInteractiveSession": False, "toolPermissionContext": None, "tools": tools})
        except Exception:
            desc = tool.name
        schema = {
            "name": tool.name,
            "description": desc,
            "input_schema": tool.json_schema(),
        }
        if tool.strict:
            schema["strict"] = True
        schemas.append(schema)
    return schemas


# ============================================================================
# 消息归一化  (对应原版 normalizeMessagesForAPI + adjustIndexToPreserveAPIInvariants)
# ============================================================================
def normalize_messages_for_api(messages: list[Message]) -> list[dict]:
    """把内部 Message 列表归一化为发给 API 的 messages 数组。

    - system 消息(UI-only)被剥离(不发给 API;其内容已在 system prompt 里)
    - tool_use_summary / attachment / progress 等元消息被剥离
    - 保证每个 tool_result 紧跟在产生它的 tool_use 之后(adjustIndexToPreserveAPIInvariants)
    - 压缩边界之前的消息被截断(getMessagesAfterCompactBoundary)
    """
    # 取压缩边界之后的消息
    visible = _after_compact_boundary(messages)

    out: list[dict] = []
    pending_tool_results: list[dict] = []  # tool_result 块要并入下一条 user 消息
    last_role: str | None = None

    def flush_tool_results():
        nonlocal pending_tool_results
        if pending_tool_results:
            out.append({"role": "user", "content": pending_tool_results})
            pending_tool_results = []
            last_role_set("user")

    def last_role_set(r: str):
        nonlocal last_role
        last_role = r

    for msg in visible:
        if msg.type not in ("user", "assistant"):
            continue
        content = msg.message.get("content")
        if content is None:
            continue

        if msg.type == "user":
            # user 消息:可能是文本/tool_result/图片
            blocks = _to_content_blocks(content)
            # 分离 tool_result 与其他
            tr = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
            other = [b for b in blocks if not (isinstance(b, dict) and b.get("type") == "tool_result")]
            pending_tool_results.extend(tr)
            if other:
                # 有非 tool_result 内容,先 flush 待处理的 tool_result,再加这条
                flush_tool_results()
                if last_role == "user":
                    # 合并到上一条 user 消息(API 要求交替)
                    _merge_into_last(out, {"role": "user", "content": other})
                else:
                    out.append({"role": "user", "content": other})
                    last_role_set("user")
        else:  # assistant
            flush_tool_results()
            blocks = _to_content_blocks(content)
            if last_role == "assistant":
                _merge_into_last(out, {"role": "assistant", "content": blocks})
            else:
                out.append({"role": "assistant", "content": blocks})
                last_role_set("assistant")

    flush_tool_results()

    # 确保 tool_use/tool_result 配对完整:若有未配对的 tool_use,补一个空 tool_result
    out = _ensure_tool_pairs(out)
    # 确保首条是 user(Anthropic 要求)
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": "(conversation start)"})
    return out


def _after_compact_boundary(messages: list[Message]) -> list[Message]:
    idx = -1
    for i, m in enumerate(messages):
        if getattr(m, "is_compact_summary", False):
            idx = i
    return messages[idx + 1 :] if idx != -1 else list(messages)


def _to_content_blocks(content: Any) -> list:
    """把 content(string | list | dataclass blocks)统一成 API 块列表。"""
    if isinstance(content, str):
        return [text_block(content)] if content else []
    if isinstance(content, list):
        out = []
        for b in content:
            if isinstance(b, dict):
                out.append(b)
            elif hasattr(b, "type"):
                out.append(_block_to_dict(b))
            else:
                out.append(b)
        return out
    if hasattr(content, "type"):
        return [_block_to_dict(content)]
    return []


def _block_to_dict(b: Any) -> dict:
    """把 dataclass 内容块转成 API dict。"""
    if isinstance(b, ToolUseBlock):
        return {"type": "tool_use", "id": b.id, "name": b.name, "input": b.input}
    if isinstance(b, ThinkingBlock):
        return {"type": "thinking", "thinking": b.thinking, "signature": b.signature}
    # ToolResultBlock / 其他
    d: dict = {}
    for k in ("type", "tool_use_id", "content", "is_error", "cache_control", "id", "name", "input", "thinking", "signature", "source"):
        v = getattr(b, k, None)
        if v is not None or k in ("content",):
            d[k] = v
    return d


def _merge_into_last(out: list[dict], new_msg: dict) -> None:
    if not out:
        out.append(new_msg)
        return
    last = out[-1]
    last_content = last.get("content", [])
    if isinstance(last_content, str):
        last_content = [text_block(last_content)]
    if not isinstance(last_content, list):
        last_content = [last_content]
    new_content = new_msg.get("content", [])
    if isinstance(new_content, str):
        new_content = [text_block(new_content)]
    last["content"] = last_content + new_content


def _ensure_tool_pairs(messages: list[dict]) -> list[dict]:
    """每个 tool_use 必须有对应 tool_result。对应原版 adjustIndexToPreserveAPIInvariants。

    未配对的 tool_use 在其所属 assistant 消息**之后**插入合成 tool_result(user 消息),
    而非追加到末尾--追加末尾会违反 tool_result 必须紧跟 tool_use 的顺序约束:当
    unpaired tool_use 在历史中部时,末尾的 tool_result 与其被后续 user/assistant 消息
    隔开,API 返回 400(见 Problem.md Q6)。合成 result 标 is_error=True(原版语义)。"""
    tool_use_ids: set[str] = set()
    tool_result_ids: set[str] = set()
    for m in messages:
        content = m.get("content", [])
        if not isinstance(content, list):
            continue
        for b in content:
            if isinstance(b, dict):
                if b.get("type") == "tool_use" and b.get("id"):
                    tool_use_ids.add(b["id"])
                if b.get("type") == "tool_result" and b.get("tool_use_id"):
                    tool_result_ids.add(b["tool_use_id"])
    unpaired = tool_use_ids - tool_result_ids
    if not unpaired:
        return messages
    # 在每个含未配对 tool_use 的 assistant 消息之后插入合成 tool_result(保持原位顺序)
    out: list[dict] = []
    for m in messages:
        out.append(m)
        if m.get("role") != "assistant":
            continue
        content = m.get("content", [])
        if not isinstance(content, list):
            continue
        pending = [b["id"] for b in content
                   if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") in unpaired]
        if pending:
            out.append({
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": tid, "content": "[no result]", "is_error": True}
                    for tid in pending
                ],
            })
    return out


# ============================================================================
# 流式请求  (对应原版 queryModel / queryModelWithStreaming)
# ============================================================================
async def query_model_with_streaming(
    *,
    client_config: AnthropicClientConfig,
    messages: list[Message],
    system_prompt: list[str],
    thinking_config: Any,
    tools: Tools,
    model: str,
    signal: Any = None,
    options: dict | None = None,
    max_output_tokens_override: int | None = None,
    enable_prompt_caching: bool = True,
    fallback_model: str | None = None,
    original_model: str | None = None,
) -> AsyncIterator:
    """流式查询模型。按 ``get_api_provider()`` 分发;所有 provider 统一 yield Anthropic SSE 事件。

    对应原版 queryModelWithStreaming -> queryModel 的 provider 分发(行 1343/1358/1371)。
    共享预处理仅消息归一化(normalize_messages_for_api -> messagesForAPI);system blocks /
    tool schemas / thinking / betas 各 provider 自行处理(格式不同)。
    """
    options = options or {}
    # 共享:消息归一化(所有 provider 共用同一份归一化后的 messages)
    api_messages = normalize_messages_for_api(messages)

    provider = get_api_provider()
    if provider == OPENAI:
        from ccp.api.providers.openai import query_model_openai

        async for ev in query_model_openai(
            api_messages=api_messages, system_prompt=system_prompt, tools=tools,
            model=model, thinking_config=thinking_config, options=options,
            max_output_tokens_override=max_output_tokens_override,
            enable_prompt_caching=enable_prompt_caching, signal=signal,
        ):
            yield ev
        return
    if provider == GROK:
        from ccp.api.providers.grok import query_model_grok

        async for ev in query_model_grok(
            api_messages=api_messages, system_prompt=system_prompt, tools=tools,
            model=model, thinking_config=thinking_config, options=options,
            max_output_tokens_override=max_output_tokens_override,
            enable_prompt_caching=enable_prompt_caching, signal=signal,
        ):
            yield ev
        return
    if provider == GEMINI:
        from ccp.api.providers.gemini import query_model_gemini

        async for ev in query_model_gemini(
            api_messages=api_messages, system_prompt=system_prompt, tools=tools,
            model=model, thinking_config=thinking_config, options=options,
            max_output_tokens_override=max_output_tokens_override,
            enable_prompt_caching=enable_prompt_caching, signal=signal,
        ):
            yield ev
        return
    if provider == BEDROCK:
        from ccp.api.providers.bedrock import query_model_bedrock

        async for ev in query_model_bedrock(
            api_messages=api_messages, system_prompt=system_prompt, tools=tools,
            model=model, client_config=client_config, thinking_config=thinking_config,
            options=options, max_output_tokens_override=max_output_tokens_override,
            enable_prompt_caching=enable_prompt_caching, signal=signal,
        ):
            yield ev
        return
    if provider == VERTEX:
        from ccp.api.providers.vertex import query_model_vertex

        async for ev in query_model_vertex(
            api_messages=api_messages, system_prompt=system_prompt, tools=tools,
            model=model, client_config=client_config, thinking_config=thinking_config,
            options=options, max_output_tokens_override=max_output_tokens_override,
            enable_prompt_caching=enable_prompt_caching, signal=signal,
        ):
            yield ev
        return

    # firstParty / foundry -> Anthropic-native(同请求/响应格式)
    async for ev in _query_anthropic(
        api_messages=api_messages, system_prompt=system_prompt, tools=tools,
        model=model, client_config=client_config, thinking_config=thinking_config,
        options=options, max_output_tokens_override=max_output_tokens_override,
        enable_prompt_caching=enable_prompt_caching, signal=signal,
        fallback_model=fallback_model, original_model=original_model or model,
    ):
        yield ev


def _synthesize_sse_from_message(msg: dict) -> list[dict]:
    """N3:把非流式 message dict 合成为 SSE 事件序列(对齐 Anthropic 流式事件格式)。

    供 _query_anthropic 流式失败后降级非流式路径 yield。query.py 消费端按
    message_start / content_block_start / content_block_delta / content_block_stop
    / message_delta / message_stop 顺序处理,故合成须对齐该序列。
    """
    usage = msg.get("usage") or {}
    # message_start:message 含 id/model/usage(content 消费端不读,置空对齐流式)
    start_msg = {k: v for k, v in msg.items() if k != "content"}
    start_msg["content"] = []
    events: list[dict] = [{"type": "message_start", "message": start_msg}]
    content = msg.get("content") or []
    for i, block in enumerate(content):
        btype = block.get("type", "text")
        # content_block_start:空载体(对齐流式 start 块,内容由 delta 填充)
        if btype == "tool_use":
            start_block = {"type": "tool_use", "id": block.get("id"),
                           "name": block.get("name"), "input": {}}
        elif btype == "thinking":
            start_block = {"type": "thinking", "thinking": "", "signature": ""}
        else:  # text
            start_block = {"type": "text", "text": ""}
        events.append({"type": "content_block_start", "index": i, "content_block": start_block})
        # content_block_delta
        if btype == "tool_use":
            events.append({"type": "content_block_delta", "index": i,
                           "delta": {"type": "input_json_delta",
                                     "partial_json": json.dumps(block.get("input", {}))}})
        elif btype == "thinking":
            events.append({"type": "content_block_delta", "index": i,
                           "delta": {"type": "thinking_delta", "thinking": block.get("thinking", "")}})
            sig = block.get("signature")
            if sig:
                events.append({"type": "content_block_delta", "index": i,
                               "delta": {"type": "signature_delta", "signature": sig}})
        else:  # text
            events.append({"type": "content_block_delta", "index": i,
                           "delta": {"type": "text_delta", "text": block.get("text", "")}})
        events.append({"type": "content_block_stop", "index": i})
    # message_delta / message_stop
    events.append({"type": "message_delta",
                   "delta": {"stop_reason": msg.get("stop_reason"),
                             "stop_sequence": msg.get("stop_sequence")},
                   "usage": {"output_tokens": usage.get("output_tokens", 0)}})
    events.append({"type": "message_stop"})
    return events


async def _non_streaming_fallback(config, params: dict, streaming_err: Exception) -> AsyncIterator:
    """N3:流式失败后降级非流式,合成 SSE 事件。对应原版 executeNonStreamingRequest。

    调 non_streaming_request 取完整 message dict,再 _synthesize_sse_from_message
    合成事件 yield。非流式也失败则抛原流式错误(保留原始失败原因,交 query() 处理)。
    """
    from ccp.api.with_retry import non_streaming_request
    # 非流式请求不含 stream 参数
    nonstream_params = {k: v for k, v in params.items() if k != "stream"}
    try:
        msg = await non_streaming_request(config, nonstream_params)
    except Exception:  # noqa: BLE001
        # 降级也失败:抛原流式错误(保留原始失败上下文)
        raise streaming_err
    for event in _synthesize_sse_from_message(msg):
        yield event


async def _query_anthropic(
    *,
    api_messages: list[dict],
    system_prompt: list[str],
    tools: Tools,
    model: str,
    client_config: AnthropicClientConfig,
    thinking_config: Any,
    options: dict,
    max_output_tokens_override: int | None = None,
    enable_prompt_caching: bool = True,
    signal: Any = None,
    fallback_model: str | None = None,
    original_model: str | None = None,
) -> AsyncIterator:
    """Anthropic-native 流式请求(firstParty / foundry)。

    yield StreamEvent(dict):message_start / content_block_start / content_block_delta
    / content_block_stop / message_delta / message_stop / ping / error。
    """
    is_agentic = options.get("isAgenticQuery", True)

    # 构造 system blocks
    system = build_system_prompt_blocks(system_prompt, enable_prompt_caching)

    # tool schemas
    tool_schemas = await build_tool_schemas(tools)

    # max_tokens
    max_tokens = max_output_tokens_override or get_max_output_tokens_for_model(model)

    # thinking
    thinking_param = _build_thinking_param(thinking_config, model, max_tokens)

    # betas
    betas = get_model_betas(model, is_agentic_query=is_agentic)

    params: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": api_messages,
        "stream": True,
    }
    if system:
        params["system"] = system
    if tool_schemas:
        params["tools"] = tool_schemas
    if thinking_param is not None:
        params["thinking"] = thinking_param
    temperature = options.get("temperature")
    if temperature is not None:
        params["temperature"] = temperature

    # betas 走 anthropic-beta 头
    headers = build_request_headers(client_config)
    if betas:
        headers["anthropic-beta"] = ",".join(betas)

    url = messages_url(client_config)

    import httpx

    timeout = float(options.get("timeout", 600.0))
    # 529(过载)重试 + 模型降级(对应原版 withRetry 的 FallbackTriggeredError)
    from ccp.api.errors import (
        FallbackTriggeredError, is_overloaded_error, is_retryable_error,
        APIConnectionError, APIConnectionTimeoutError,
    )
    from ccp.api.with_retry import MAX_529_RETRIES, MAX_529_TOTAL_RETRIES, _backoff_ms
    import asyncio as _aio
    consecutive_529 = 0
    # N3:可恢复错误(非 529:429/500/502/503/连接错误)重试上限,耗尽后降级非流式
    # (对应原版 executeNonStreamingRequest)。仅在连接阶段失败(未 yield 任何事件)
    # 时降级;mid-stream 失败(已 yield 部分事件)不降级,避免 StreamingToolExecutor
    # 重复执行工具(对齐原版 inc-4258 / tengu_disable_streaming_to_non_streaming_fallback 顾虑)。
    recoverable_attempts = 0
    MAX_RECOVERABLE_RETRIES = 4
    while True:
        try:
            async with httpx.AsyncClient(timeout=timeout) as http:
                async with http.stream("POST", url, json=params, headers=headers) as resp:
                    if resp.status_code != 200:
                        body = await _safe_read_body(resp)
                        from ccp.api.errors import make_api_error_from_response
                        err = make_api_error_from_response(resp.status_code, body)
                        if is_overloaded_error(err):
                            consecutive_529 += 1
                            if (consecutive_529 >= MAX_529_RETRIES
                                    and fallback_model and original_model):
                                raise FallbackTriggeredError(original_model, fallback_model)
                            # N2 修复:无 fallback 时硬上限,避免 while True 无限重试
                            # (原版 withRetry 有 max_retries 总体上限)。达到后抛 APIError,
                            # 交 query() 的 except APIError 处理,而非挂起 agent。
                            if consecutive_529 >= MAX_529_TOTAL_RETRIES:
                                raise err
                            # 退避重试(对应原版 withRetry 指数退避)
                            await _aio.sleep(_backoff_ms(consecutive_529) / 1000)
                            continue
                        # N3:可恢复错误(非529)重试耗尽后降级非流式;不可恢复直接抛
                        if is_retryable_error(err):
                            if recoverable_attempts < MAX_RECOVERABLE_RETRIES:
                                recoverable_attempts += 1
                                await _aio.sleep(_backoff_ms(recoverable_attempts) / 1000)
                                continue
                            async for ev in _non_streaming_fallback(client_config, params, err):
                                yield ev
                            return
                        raise err
                    # 成功:逐行 yield SSE 事件
                    async for event in _iter_sse(resp):
                        yield event
                    return
        except FallbackTriggeredError:
            raise
        except APIError:
            raise
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as e:
            # N3:连接错误重试耗尽后降级非流式(未 yield 任何事件,安全)
            if recoverable_attempts < MAX_RECOVERABLE_RETRIES:
                recoverable_attempts += 1
                await _aio.sleep(_backoff_ms(recoverable_attempts) / 1000)
                continue
            cerr = (APIConnectionTimeoutError(str(e))
                    if "timeout" in str(e).lower() else APIConnectionError(str(e)))
            async for ev in _non_streaming_fallback(client_config, params, cerr):
                yield ev
            return


def _build_thinking_param(thinking_config: Any, model: str, max_tokens: int) -> dict | None:
    """构造 thinking 参数。对应原版 thinkingConfig 解析。"""
    import os

    if os.environ.get("KEXUEHE1L_DISABLE_THINKING"):
        return None
    if thinking_config is None:
        return None
    if isinstance(thinking_config, dict):
        if thinking_config.get("type") == "enabled":
            budget = thinking_config.get("budget_tokens", min(max_tokens - 1, 10000))
            budget = min(budget, max_tokens - 1)
            return {"type": "enabled", "budget_tokens": max(1024, budget)}
        if thinking_config.get("type") == "disabled":
            return {"type": "disabled"}
    # 默认按 max_tokens 比例给 thinking 预算
    if max_tokens > 2048:
        budget = min(max_tokens - 1, 10000)
        return {"type": "enabled", "budget_tokens": max(1024, budget)}
    return None


async def _safe_read_body(resp) -> dict:
    try:
        raw = await resp.aread()
        return json.loads(raw)
    except Exception:
        return {}


async def _iter_sse(resp) -> AsyncIterator:
    """解析 SSE 流为事件 dict。委托共享 ``iter_sse``(无 done_terminator)。

    保留此名以兼容现有测试;Anthropic 格式 ``event: <type>`` + ``data: <json>`` 两行式。
    """
    async for event in iter_sse(resp):
        yield event
