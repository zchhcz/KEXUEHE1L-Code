"""核心 agentic 循环。对应原版 src/query.ts 的 query() async generator。

while(True):
  阶段1 预处理消息(normalize 在 api 层)
  阶段2 流式调用 API(query_model_with_streaming),收 BetaRawMessageStreamEvent
       累积 assistant 消息内容块(text/thinking/tool_use)
       yield UI 事件(流式文本/工具调用/结果)
  阶段3 若有 tool_use -> run_tools 执行 -> 结果回传 -> continue
  阶段4 终止判定:无 tool_use / 中断 / 超 max_turns / 超 token 预算
  错误恢复:max_output_tokens 提升、prompt-too-long 压缩重试
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from ccp.Tool import ToolUseContext, Tools
from ccp.api.client import AnthropicClientConfig
from ccp.api import claude as api
from ccp.api.errors import APIError, FallbackTriggeredError, is_prompt_too_long_error, is_retryable_error
from ccp.cost.tracker import CostTracker
from ccp.services.compact.auto_compact import (
    AutoCompactTrackingState,
    auto_compact_if_needed,
    estimate_max_turn_growth,
    get_auto_compact_threshold,
    get_effective_context_window,
    is_auto_compact_enabled,
    should_auto_compact,
)
from ccp.services.compact.compact import build_post_compact_messages, stream_compact_summary, PROMPT_TOO_LONG_ERROR_MESSAGE
from ccp.services.compact.micro_compact import microcompact_messages, update_last_query_ts
from ccp.services.compact.reactive_compact import is_withheld_prompt_too_long, try_reactive_compact
from ccp.services.compact.prompt import get_compact_prompt
from ccp.services.compact.token_estimation import estimate_message_tokens
from ccp.services.context_collapse import (
    apply_collapses_if_needed,
    is_context_collapse_enabled,
    recover_from_overflow,
)
from ccp.session.messages import (
    Message,
    Usage,
    make_assistant_message,
    make_tool_result_message,
    tool_use_block,
)
from ccp.services.tools.orchestration import MessageUpdate, run_tools
from ccp.services.tools.streaming_executor import run_tools_streaming
from ccp.utils.model import get_max_output_tokens_for_model, get_max_output_tokens_upper_limit

# ============================================================================
# 终止原因
# ============================================================================
@dataclass
class QueryResult:
    reason: str  # completed | interrupted | max_turns | error | budget_exceeded
    messages: list[Message] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    error: str | None = None


# UI 事件类型(query yield 给 REPL 渲染)
# {type: 'stream', ...} 流式增量;{type: 'assistant', message} 完整消息;等


@dataclass
class QueryParams:
    messages: list[Message]
    system_prompt: list[str]
    tools: Tools
    model: str
    client_config: AnthropicClientConfig
    thinking_config: Any = None
    can_use_tool: Any = None
    max_turns: int = 50
    max_budget_usd: float | None = None
    abort_signal: Any = None
    enable_prompt_caching: bool = True
    cost_tracker: CostTracker | None = None
    # MCP 客户端(供 MCPTool.call 路由)与来源标识
    mcp_clients: list = field(default_factory=list)
    query_source: str | None = None
    fallback_model: str | None = None
    # 权限上下文(RC-3/M5:从 settings + permission_mode 装配,注入 ToolUseContext;
    # None 时 _build_tool_use_context 用 ToolUseContext 默认空 pctx)
    tool_permission_context: Any = None
    # denial tracking(跨轮持久,同一对象引用传入 ToolUseContext.local_denial_tracking)
    denial_tracking: Any = None
    # 压缩相关
    auto_compact_tracking: Any = None  # AutoCompactTrackingState
    # 文件状态缓存(跨轮持久 dict,Read 写入/Edit 校验;见 Problem.md S3/S4)
    read_file_state: Any = None
    cwd: str | None = None
    transcript_path: str | None = None
    has_attempted_reactive_compact: bool = False
    # 子 agent runner(由 QueryEngine.spawn_subagent 注入)
    agent_runner: Any = None
    # 会话标识(供 Goal 持久化等);transcript_path 已于上方定义,勿重复
    session_id: str | None = None
    # 回调
    on_event: Any = None  # 事件回调(同步)


async def query(params: QueryParams) -> AsyncIterator:
    """核心查询循环。async generator,yield UI 事件。

    对应原版 query():外层 query() 调内层 queryLoop()。
    """
    # 直接操作 engine 传入的消息列表(对应原版 state.messages 就地变更)
    messages = params.messages
    tools = params.tools
    model = params.model
    thinking_config = params.thinking_config
    turn = 0
    total_usage = Usage()
    max_output_recovery_count = 0
    MAX_OUTPUT_RECOVERY = 3  # MAX_OUTPUT_TOKENS_RECOVERY_LIMIT
    max_output_override = None  # 持久:Stage1 silent escalate 后设为 64K 上限
    # 可重试 API 错误的独立重试计数(不消耗 agentic max_turns 配额,
    # 但设上限防无限重试--见 Problem.md Q2)
    retry_count = 0
    MAX_API_RETRIES = 5
    # N8:Stop hook 递归防护。Stop hook blocking -> continue -> 模型再完成 -> 再触发
    # Stop hook 时,query.ts 把 stopHookActive 置 true 传入 executeStopHooks,供 cooperative
    # hook 避免无限 blocking。对齐原版:next_turn(工具执行)保留,compact/recovery/escalate 重置。
    stop_hook_active = False

    # langfuse trace(对应原版 createTrace):包整个 query 循环。
    # 无凭证返 None(no-op)。子 agent 由调用方传 ownsTrace 守卫,此处简化:
    # 主循环与子 agent 各自建 trace(端口无 toolUseContext.langfuseTrace 传递链)。
    from ccp.services.analytics import (
        capture_exception_sentry,
        end_langfuse_trace,
        start_langfuse_trace,
    )

    _langfuse_trace = start_langfuse_trace(
        f"agent-run:{params.query_source}" if getattr(params, "query_source", None) else "agent-run",
        session_id=getattr(params, "session_id", None),
        model=model,
        provider=getattr(params, "client_config", None) and "anthropic",
        query_source=getattr(params, "query_source", None),
    )

    async def emit(event: dict):
        """把事件同时回给调用方(on_event)与生成器 yield。"""
        if params.on_event is not None:
            try:
                params.on_event(event)
            except Exception:
                pass

    _query_error: BaseException | None = None
    try:
        while True:
            # 中断检查
            if _aborted(params):
                yield {"type": "done", "reason": "interrupted"}
                return

            if turn >= params.max_turns:
                yield {"type": "done", "reason": "max_turns"}
                return

            # 预算检查
            if params.max_budget_usd and params.cost_tracker:
                if params.cost_tracker.total_cost_usd >= params.max_budget_usd:
                    yield {"type": "done", "reason": "budget_exceeded"}
                    return

            # ── 阶段1:压缩预处理(microcompact + autoCompact)──
            update_last_query_ts()
            # microcompact:清旧 tool_result(接近阈值时)
            mc_threshold = get_auto_compact_threshold(params.model)
            cur_tokens = estimate_message_tokens(messages)
            mc = microcompact_messages(messages, params, params.query_source,
                                        token_usage=cur_tokens, threshold=mc_threshold)
            if mc.cleared_tool_use_ids:
                messages[:] = mc.messages  # 就地替换
                snip_freed = cur_tokens - estimate_message_tokens(messages)
            else:
                snip_freed = 0

            # context collapse:token 接近阈值时 stage 颗粒化摘要 + 投影(若启用)
            if is_context_collapse_enabled():
                cc = await apply_collapses_if_needed(messages, _build_tool_use_context(params, messages),
                                                     params.query_source)
                if cc.messages is not messages:
                    messages[:] = cc.messages

            # autoCompact:预测性(单轮增长将超阈值)或已达阈值 -> 压缩
            if is_auto_compact_enabled() and params.auto_compact_tracking is not None:
                predictive_threshold = get_effective_context_window(params.model) - estimate_max_turn_growth(params.model)
                if (cur_tokens >= predictive_threshold
                        or should_auto_compact(messages, params.model, params.query_source,
                                                snip_tokens_freed=snip_freed)):
                    ac = await auto_compact_if_needed(
                        messages, client_config=params.client_config, model=params.model,
                        query_source=params.query_source, tracking=params.auto_compact_tracking,
                        snip_tokens_freed=snip_freed, transcript_path=params.transcript_path,
                        cwd=params.cwd,
                    )
                    if ac.get("was_compacted") and ac.get("compaction_result"):
                        new_msgs = build_post_compact_messages(ac["compaction_result"])
                        for m in new_msgs:
                            yield {"type": "post_compact_message", "message": m}
                        messages[:] = new_msgs  # 就地替换为压缩后历史
                        yield {"type": "warning", "message": "auto-compacted conversation to save context"}

            # ── 阶段2:流式调用 API ──
            # max_output_override 持久:Stage1 silent escalate 后保持 64K(无 env 覆盖时)

            try:
                _turn_start = time.perf_counter()  # C9:统计单轮 API 耗时
                assistant_msg, tool_uses, usage, stop_reason = await _stream_turn(
                    params, messages, max_output_override, emit
                )
            except FallbackTriggeredError as e:
                # 模型降级:切 fallback_model,清本轮累积,发警告,重试整轮流式
                # (本轮 assistant_msg/tool_results 尚未 append,无需清理)
                params.model = e.fallback_model
                params.fallback_model = None  # 避免再次触发降级
                model = params.model
                yield {
                    "type": "warning",
                    "message": f"Switched to {e.fallback_model} due to high demand for {e.original_model}",
                }
                # N8:模型降级重置递归标记(对齐原版非 next_turn 转移重置 stopHookActive)
                stop_hook_active = False
                continue
            except APIError as e:
                if is_prompt_too_long_error(e):
                    drained_any = False
                    if is_context_collapse_enabled():
                        drained = recover_from_overflow(messages, params.query_source)
                        if drained.committed > 0:
                            messages[:] = drained.messages
                            yield {"type": "warning", "message": "drained staged context collapses (prompt too long)"}
                            drained_any = True
                            # N8:collapse drain 重置(collapse_drain_retry)
                            stop_hook_active = False
                            continue
                    if not drained_any and not params.has_attempted_reactive_compact:
                        params.has_attempted_reactive_compact = True
                        rc = await try_reactive_compact(
                            has_attempted=False, aborted=_aborted(params), messages=messages,
                            client_config=params.client_config, model=params.model,
                            transcript_path=params.transcript_path, cwd=params.cwd,
                        )
                        if rc is not None:
                            new_msgs = build_post_compact_messages(rc)
                            for m in new_msgs:
                                yield {"type": "post_compact_message", "message": m}
                            messages[:] = new_msgs
                            yield {"type": "warning", "message": "reactively compacted conversation (prompt too long)"}
                            # N8:reactive compact 重置(reactive_compact_retry)
                            stop_hook_active = False
                            continue
                    yield {"type": "warning", "message": "prompt too long; truncating history"}
                    await _compact_history(messages, client_config=params.client_config, model=params.model)
                    # N8:压缩重置(历史被重构,"上一轮 Stop hook blocked" 上下文失效)
                    stop_hook_active = False
                    continue
                if is_retryable_error(e) and retry_count < MAX_API_RETRIES:
                    retry_count += 1
                    yield {"type": "warning", "message": f"retryable API error: {e}; retrying ({retry_count}/{MAX_API_RETRIES})"}
                    continue
                yield {"type": "error", "error": str(e), "status": getattr(e, "status", 0)}
                yield {"type": "done", "reason": "error", "error": str(e)}
                return

            # 流式调用成功完成一轮才计 turn:错误恢复(降级/PTL/重试)的 continue
            # 不消耗 max_turns 配额(见 Problem.md Q2)。重试另有 retry_count 上限防死循环。
            turn += 1
            total_usage = total_usage.add(usage)
            if params.cost_tracker:
                # C9 修复:原 total_api_duration_ms 永不累加 -> format_total_cost 恒显 0.0s
                params.cost_tracker.add_usage(
                    model, usage, duration_ms=(time.perf_counter() - _turn_start) * 1000.0
                )

            if assistant_msg is not None:
                messages.append(assistant_msg)
                yield {"type": "assistant", "message": assistant_msg, "usage": usage}

            # ── max_output_tokens 两阶段恢复 ──(对应原版 isWithheldMaxOutputTokens)
            if stop_reason == "max_tokens":
                import os as _os
                env_cap = _os.environ.get("KEXUEHE1L_MAX_OUTPUT_TOKENS")
                # Stage1:silent escalate 到 64K 上限(仅首次,无 env 覆盖时)
                if (max_output_override is None and not env_cap):
                    max_output_override = get_max_output_tokens_upper_limit(model)
                    # 静默重试,不注入消息
                    # N8:escalate 重置(max_output_tokens_escalate)
                    stop_hook_active = False
                    continue
                # Stage2:注入恢复提示(最多 MAX_OUTPUT_RECOVERY 次)
                if max_output_recovery_count < MAX_OUTPUT_RECOVERY:
                    max_output_recovery_count += 1
                    messages.append(Message(
                        type="user",
                        is_meta=True,
                        message={"role": "user", "content":
                            "Output token limit hit. Resume directly - no apology, no recap of what "
                            "you were doing. Pick up mid-thought if that is where the cut happened. "
                            "Break remaining work into smaller pieces."},
                    ))
                    yield {"type": "warning", "message": "output truncated; resuming with recovery prompt"}
                    # N8:输出恢复重置(非 next_turn 转移)
                    stop_hook_active = False
                    continue
                # 恢复耗尽:surface 错误
                yield {"type": "error", "error": "output token limit reached and recovery exhausted"}
                yield {"type": "done", "reason": "error", "error": "output token limit exhausted"}
                return

            # ── 阶段3:执行工具 ──
            if not tool_uses:
                # ── Stop hooks(无工具调用,即将完成)──
                try:
                    from ccp.services.hooks import execute_stop_hooks
                    ctx = _build_tool_use_context(params, messages)
                    stop_result = await execute_stop_hooks(messages, ctx,
                                                           stop_hook_active=stop_hook_active)
                    if stop_result.blocking_error:
                        # 阻止完成:注入反馈消息,继续循环(对应原版 stop_hook_blocking)
                        # N8:置 stop_hook_active=True,下一轮 Stop hook 据此避免重复 blocking
                        # (对齐原版 query.ts:1590 stop_hook_blocking 转移置 stopHookActive=true)
                        stop_hook_active = True
                        messages.append(Message(
                            type="user",
                            is_meta=True,
                            message={"role": "user", "content":
                                f"Stop hook feedback:\n{stop_result.blocking_error.blocking_error}"},
                        ))
                        yield {"type": "warning", "message": "stop hook blocked completion; continuing"}
                        continue
                    if stop_result.prevent_continuation:
                        yield {"type": "done", "reason": "stop_hook_prevented"}
                        return
                except Exception:
                    pass
                # 无工具调用 -> 完成
                yield {"type": "done", "reason": "completed", "usage": total_usage}
                return

            # 构造 tool_use_context
            tool_use_context = _build_tool_use_context(params, messages)
            # 收集 assistant 消息(供 run_tools 找 parent)
            assistant_messages = [m for m in messages if m.type == "assistant"][-3:]

            tool_result_msgs: list[Message] = []
            # 流式执行器:并发安全工具并行 + Bash 错误级联 + 进度即时产出
            runner = run_tools_streaming if _streaming_executor_enabled() else run_tools
            async for update in runner(tool_uses, assistant_messages, params.can_use_tool, tool_use_context):
                if update.message is not None:
                    messages.append(update.message)
                    tool_result_msgs.append(update.message)
                    yield {
                        "type": "tool_result",
                        "tool_use_id": update.tool_use_id,
                        "message": update.message,
                        "result_block": update.result_block,
                    }
            # 继续循环
    except BaseException as e:
        # 捕获未预期异常上报 Sentry(对应原版 captureException);GeneratorExit
        # 是正常生成器关闭,不上报。重新抛出保持原有语义。
        _query_error = e
        if not isinstance(e, (GeneratorExit, StopAsyncIteration)):
            try:
                capture_exception_sentry(e)
            except Exception:
                pass
        raise
    finally:
        # langfuse trace 结束(对应原版 endTrace + flushLangfuse)。
        # interrupted -> WARNING;error -> ERROR;正常 -> DEFAULT。
        if _query_error is not None and not isinstance(_query_error, (GeneratorExit, StopAsyncIteration)):
            end_langfuse_trace(_langfuse_trace, status="error")
        else:
            end_langfuse_trace(_langfuse_trace)
        # 资源清理已下放到各子生成器:run_tools_streaming 的 finally 在被放弃时经
        # GeneratorExit 取消未完成工具任务(见 streaming_executor.cancel_pending);
        # _stream_turn 的 API 流由 async generator 帧回收关闭。query() 本身无跨轮
        # 悬挂资源,故 finally 无额外动作(Problem.md Q3)。


async def _stream_turn(params, messages, max_output_override, emit) -> tuple:
    """执行一轮流式调用,返回 (assistant_msg, tool_uses, usage, stop_reason)。"""
    tool_uses: list = []
    content_blocks: list = []
    current_block: dict | None = None
    current_input_json: list[str] = []
    message_id: str | None = None
    model_used = params.model
    usage = Usage()
    stop_reason: str | None = None
    has_text = False

    async for event in api.query_model_with_streaming(
        client_config=params.client_config,
        messages=messages,
        system_prompt=params.system_prompt,
        thinking_config=params.thinking_config,
        tools=params.tools,
        model=params.model,
        options={"isAgenticQuery": True},
        max_output_tokens_override=max_output_override,
        enable_prompt_caching=params.enable_prompt_caching,
        fallback_model=params.fallback_model,
        original_model=params.model,
    ):
        etype = event.get("type")

        if etype == "message_start":
            msg = event.get("message", {})
            message_id = msg.get("id")
            model_used = msg.get("model", model_used)
            u = msg.get("usage", {})
            usage = Usage(
                input_tokens=u.get("input_tokens", 0),
                output_tokens=u.get("output_tokens", 0),
                cache_creation_input_tokens=u.get("cache_creation_input_tokens", 0),
                cache_read_input_tokens=u.get("cache_read_input_tokens", 0),
            )
            yield_event = {"type": "message_start", "message_id": message_id, "model": model_used, "usage": usage}
            params.on_event(yield_event) if params.on_event else None

        elif etype == "content_block_start":
            cb = event.get("content_block", {})
            current_block = dict(cb)
            current_input_json = []
            if cb.get("type") == "tool_use":
                yield_event = {"type": "tool_use_start", "tool_use_id": cb.get("id"), "name": cb.get("name")}
                params.on_event(yield_event) if params.on_event else None

        elif etype == "content_block_delta":
            delta = event.get("delta", {})
            dtype = delta.get("type")
            if dtype == "text_delta":
                text = delta.get("text", "")
                if current_block and current_block.get("type") == "text":
                    current_block["text"] = current_block.get("text", "") + text
                yield_event = {"type": "assistant_text", "text": text}
                params.on_event(yield_event) if params.on_event else None
                has_text = True
            elif dtype == "thinking_delta":
                thinking = delta.get("thinking", "")
                if current_block and current_block.get("type") == "thinking":
                    current_block["thinking"] = current_block.get("thinking", "") + thinking
                yield_event = {"type": "assistant_thinking", "thinking": thinking}
                params.on_event(yield_event) if params.on_event else None
            elif dtype == "signature_delta":
                if current_block:
                    current_block["signature"] = current_block.get("signature", "") + delta.get("signature", "")
            elif dtype == "input_json_delta":
                pj = delta.get("partial_json", "")
                current_input_json.append(pj)

        elif etype == "content_block_stop":
            if current_block is not None:
                if current_block.get("type") == "tool_use":
                    raw_json = "".join(current_input_json)
                    try:
                        inp = json.loads(raw_json) if raw_json else {}
                    except json.JSONDecodeError:
                        inp = {}
                    current_block["input"] = inp
                    tool_uses.append(current_block)
                    yield_event = {"type": "tool_use_complete", "tool_use": current_block}
                    params.on_event(yield_event) if params.on_event else None
                content_blocks.append(current_block)
                current_block = None

        elif etype == "message_delta":
            delta = event.get("delta", {})
            stop_reason = delta.get("stop_reason", stop_reason)
            u = event.get("usage", {})
            if u.get("output_tokens") is not None:
                usage.output_tokens = u["output_tokens"]

        elif etype == "message_stop":
            pass

        elif etype == "error":
            err = event.get("error", {})
            raise APIError(
                status=err.get("status", 500),
                message=err.get("message", "stream error"),
                error_type=err.get("type", "api_error"),
            )

    # 组装 assistant 消息
    api_blocks = [_normalize_block(b) for b in content_blocks]
    assistant_msg = None
    if api_blocks:
        assistant_msg = make_assistant_message(api_blocks, message_id=message_id, usage=usage, model=model_used)

    # 注:prompt-too-long 不在此处检测。原条件 `usage.input_tokens == 0` 永不成立
    # (API 调用总有非零 input token),且真实 PTL 以 APIError(4xx)形式到达,
    # 由 query() 的 `except APIError` + is_prompt_too_long_error(e) 统一处理。
    # (见 Problem.md Q1,原 _PromptTooLong 死路径已移除。)

    return assistant_msg, tool_uses, usage, stop_reason


def _normalize_block(b: dict) -> dict:
    """规整内容块为 API dict。"""
    t = b.get("type")
    if t == "text":
        return {"type": "text", "text": b.get("text", "")}
    if t == "tool_use":
        return {"type": "tool_use", "id": b.get("id", ""), "name": b.get("name", ""), "input": b.get("input", {})}
    if t == "thinking":
        return {"type": "thinking", "thinking": b.get("thinking", ""), "signature": b.get("signature", "")}
    return b


def _aborted(params) -> bool:
    sig = params.abort_signal
    if sig is None:
        return False
    if hasattr(sig, "is_set"):
        return sig.is_set()
    if hasattr(sig, "isCancelled"):
        return sig.isCancelled()
    return False


def _streaming_executor_enabled() -> bool:
    """是否启用 StreamingToolExecutor(默认开;设 0 关闭回退到批处理 run_tools)。"""
    import os

    return os.environ.get("DISABLE_STREAMING_TOOL_EXECUTOR", "").lower() not in ("1", "true", "yes", "on")


def _build_tool_use_context(params: QueryParams, messages: list[Message]) -> ToolUseContext:
    """为工具执行构造上下文。对应原版 ToolUseContext 组装。"""
    ctx = ToolUseContext(
        tools=params.tools,
        main_loop_model=params.model,
        thinking_config=params.thinking_config,
        messages=messages,
        abort_controller=params.abort_signal,
        client_config=params.client_config,
        mcp_clients=params.mcp_clients,
        query_source=params.query_source,
        is_non_interactive_session=getattr(params, "is_non_interactive", False),
        local_denial_tracking=params.denial_tracking,
        agent_runner=getattr(params, "agent_runner", None),
        session_id=getattr(params, "session_id", None),
        transcript_path=getattr(params, "transcript_path", None),
        read_file_state=getattr(params, "read_file_state", None),
    )
    # RC-3/M5:注入权限上下文(规则 + 模式)。None 则保留 ToolUseContext 默认空 pctx,
    # 避免 check_tool_permission 拿到 None 退化为 "default" 裸模式。
    pctx = getattr(params, "tool_permission_context", None)
    if pctx is not None:
        ctx.tool_permission_context = pctx
    return ctx


async def _compact_history(messages: list[Message], *, client_config: Any, model: str) -> None:
    """PTL 兜底压缩:保留最近若干消息 + API 摘要替代历史。对应原版 compact。

    L6 修复:原 P1 简化用固定字符串 ``[Earlier conversation history compacted...]``
    完全丢弃历史信息;现调 stream_compact_summary 生成真实摘要。输入按 token
    上限截断(从最旧丢起,保留近期),避免摘要请求自身 PTL(此处已是三层压缩失败
    的兜底,messages 通常超模型上下文);摘要失败/PTL 回退固定字符串,绝不抛出
    (兜底路径必须成功)。
    """
    if len(messages) <= 6:
        return
    # 保留最后 4 条,其余用摘要替代
    kept = messages[-4:]
    to_summarize = messages[:-4]

    # L6:截断输入到安全 token 上限(从最新向最旧累加,保留近期上下文),
    # 避免摘要请求自身 PTL(兜底场景下 messages 常超模型上下文)。
    MAX_SUMMARY_INPUT_TOKENS = 50_000
    truncated: list[Message] = []
    total = 0
    for m in reversed(to_summarize):
        t = estimate_message_tokens([m])
        if truncated and total + t > MAX_SUMMARY_INPUT_TOKENS:
            break
        truncated.insert(0, m)
        total += t

    summary_text = ""
    if truncated:
        try:
            prompt = get_compact_prompt(None)
            summary_text, _usage = await stream_compact_summary(
                truncated, prompt, client_config=client_config, model=model,
            )
            # PTL 或 API 错误:回退固定字符串(stream_compact_summary 以
            # PROMPT_TOO_LONG_ERROR_MESSAGE 起始表示 PTL,空串表示其他错误)
            if not summary_text or summary_text.startswith(PROMPT_TOO_LONG_ERROR_MESSAGE):
                summary_text = ""
        except Exception:  # noqa: BLE001
            summary_text = ""

    content = summary_text or "[Earlier conversation history compacted to save context.]"
    summary = Message(
        type="system",
        subtype="compact_summary",
        content=content,
        is_compact_summary=True,
    )
    messages.clear()
    messages.append(summary)
    messages.extend(kept)
