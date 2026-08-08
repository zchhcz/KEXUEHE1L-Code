"""Hooks 集成入口。对应原版 src/services/tools/toolHooks.ts (runPreToolUseHooks /
runPostToolUseHooks) + src/utils/hooks.ts (executePreToolHooks / executePostToolHooks /
executeStopHooks / executeUserPromptSubmitHooks / executeSessionStartHooks /
executeSessionEndHooks / executePreCompactHooks / executePostCompactHooks)。

返回聚合 AggregatedHookResult。各事件构造 HookInput + 调 execute_hooks + aggregate。
"""

from __future__ import annotations

from typing import Any

from ccp.services.hooks.runner import aggregate_results, execute_hooks
from ccp.services.hooks.types import AggregatedHookResult, HookInput


def _base_hook_input(hook_event: str, *, cwd: str = "", session_id: str = "",
                     permission_mode: str | None = None, agent_id: str | None = None,
                     transcript_path: str = "") -> HookInput:
    return HookInput(
        hook_event_name=hook_event,
        session_id=session_id,
        transcript_path=transcript_path,
        cwd=cwd,
        permission_mode=permission_mode,
        agent_id=agent_id,
    )


async def execute_pre_tool_hooks(tool_name: str, tool_use_id: str, tool_input: dict,
                                  ctx: Any, *, settings: Any = None,
                                  signal: Any = None) -> AggregatedHookResult:
    """对应原版 executePreToolHooks。"""
    hook_input = _base_hook_input("PreToolUse", cwd=_ctx_cwd(ctx),
                                  session_id=_ctx_session_id(ctx),
                                  permission_mode=_ctx_perm_mode(ctx),
                                  transcript_path=_ctx_transcript(ctx),
                                  agent_id=getattr(ctx, "agent_id", None))
    hook_input.tool_name = tool_name
    hook_input.tool_input = tool_input
    hook_input.tool_use_id = tool_use_id
    results = await execute_hooks(hook_input, tool_use_id=tool_use_id, settings=settings,
                                  tools=getattr(ctx, "tools", None), signal=signal, context=ctx)
    return aggregate_results(results)


async def execute_post_tool_hooks(tool_name: str, tool_use_id: str, tool_input: dict,
                                   tool_response: Any, ctx: Any, *,
                                   settings: Any = None, signal: Any = None) -> AggregatedHookResult:
    """对应原版 executePostToolHooks。"""
    hook_input = _base_hook_input("PostToolUse", cwd=_ctx_cwd(ctx),
                                  session_id=_ctx_session_id(ctx),
                                  permission_mode=_ctx_perm_mode(ctx),
                                  transcript_path=_ctx_transcript(ctx),
                                  agent_id=getattr(ctx, "agent_id", None))
    hook_input.tool_name = tool_name
    hook_input.tool_input = tool_input
    hook_input.tool_use_id = tool_use_id
    hook_input.tool_response = tool_response
    results = await execute_hooks(hook_input, tool_use_id=tool_use_id, settings=settings,
                                  tools=getattr(ctx, "tools", None), signal=signal, context=ctx)
    return aggregate_results(results)


async def execute_stop_hooks(messages: list, ctx: Any, *, settings: Any = None,
                             signal: Any = None,
                             stop_hook_active: bool = False) -> AggregatedHookResult:
    """对应原版 executeStopHooks。

    N8 修复:对齐原版 -- 从 messages 提取最后一条 assistant 消息文本填入
    last_assistant_message(供 hook 检查模型最终输出,如检测敏感信息泄露),并透传
    stop_hook_active(原版 query.ts 在 stop_hook_blocking 后置 true 传入,供 cooperative
    hook 避免阻塞 -> 继续 -> 再 Stop hook 的无限递归)。
    """
    hook_input = _base_hook_input("Stop", cwd=_ctx_cwd(ctx),
                                  session_id=_ctx_session_id(ctx),
                                  permission_mode=_ctx_perm_mode(ctx),
                                  transcript_path=_ctx_transcript(ctx),
                                  agent_id=getattr(ctx, "agent_id", None))
    hook_input.last_assistant_message = _extract_last_assistant_text(messages)
    hook_input.stop_hook_active = stop_hook_active
    results = await execute_hooks(hook_input, settings=settings,
                                  tools=getattr(ctx, "tools", None), signal=signal,
                                  messages=messages, context=ctx)
    return aggregate_results(results)


async def execute_user_prompt_submit_hooks(user_input: str, ctx: Any, *,
                                            settings: Any = None, signal: Any = None) -> AggregatedHookResult:
    """对应原版 executeUserPromptSubmitHooks。"""
    hook_input = _base_hook_input("UserPromptSubmit", cwd=_ctx_cwd(ctx),
                                  session_id=_ctx_session_id(ctx),
                                  permission_mode=_ctx_perm_mode(ctx),
                                  transcript_path=_ctx_transcript(ctx),
                                  agent_id=getattr(ctx, "agent_id", None))
    # UserPromptSubmit 的 additionalContext 拼进 prompt
    results = await execute_hooks(hook_input, settings=settings,
                                  tools=getattr(ctx, "tools", None), signal=signal, context=ctx)
    agg = aggregate_results(results)
    return agg


async def execute_session_start_hooks(ctx: Any, source: str = "startup", *,
                                      settings: Any = None, signal: Any = None) -> AggregatedHookResult:
    """对应原版 executeSessionStartHooks。"""
    hook_input = _base_hook_input("SessionStart", cwd=_ctx_cwd(ctx),
                                  session_id=_ctx_session_id(ctx),
                                  permission_mode=_ctx_perm_mode(ctx),
                                  transcript_path=_ctx_transcript(ctx))
    hook_input.source = source
    results = await execute_hooks(hook_input, settings=settings,
                                  tools=getattr(ctx, "tools", None), signal=signal, context=ctx)
    return aggregate_results(results)


async def execute_session_end_hooks(ctx: Any, reason: str = "exit", *,
                                    settings: Any = None, signal: Any = None) -> AggregatedHookResult:
    """对应原版 executeSessionEndHooks。"""
    hook_input = _base_hook_input("SessionEnd", cwd=_ctx_cwd(ctx),
                                  session_id=_ctx_session_id(ctx),
                                  permission_mode=_ctx_perm_mode(ctx),
                                  transcript_path=_ctx_transcript(ctx))
    hook_input.reason = reason
    results = await execute_hooks(hook_input, settings=settings,
                                  tools=getattr(ctx, "tools", None), signal=signal, context=ctx)
    return aggregate_results(results)


async def execute_pre_compact_hooks(ctx: Any, trigger: str = "manual", *,
                                     custom_instructions: str | None = None,
                                     settings: Any = None, signal: Any = None) -> AggregatedHookResult:
    """对应原版 executePreCompactHooks。"""
    hook_input = _base_hook_input("PreCompact", cwd=_ctx_cwd(ctx),
                                  session_id=_ctx_session_id(ctx),
                                  permission_mode=_ctx_perm_mode(ctx),
                                  transcript_path=_ctx_transcript(ctx))
    hook_input.trigger = trigger
    hook_input.custom_instructions = custom_instructions
    results = await execute_hooks(hook_input, settings=settings,
                                  tools=getattr(ctx, "tools", None), signal=signal, context=ctx)
    return aggregate_results(results)


async def execute_post_compact_hooks(ctx: Any, trigger: str = "manual", *,
                                     settings: Any = None, signal: Any = None) -> AggregatedHookResult:
    """对应原版 executePostCompactHooks。"""
    hook_input = _base_hook_input("PostCompact", cwd=_ctx_cwd(ctx),
                                  session_id=_ctx_session_id(ctx),
                                  permission_mode=_ctx_perm_mode(ctx),
                                  transcript_path=_ctx_transcript(ctx))
    hook_input.trigger = trigger
    results = await execute_hooks(hook_input, settings=settings,
                                  tools=getattr(ctx, "tools", None), signal=signal, context=ctx)
    return aggregate_results(results)


# ── ctx 取值辅助 ─────────────────────────────────────────────────────────────
def _ctx_cwd(ctx: Any) -> str:
    return getattr(ctx, "cwd", None) or __import__("os").getcwd()


def _ctx_session_id(ctx: Any) -> str:
    return getattr(ctx, "session_id", "") or getattr(ctx, "agent_id", "") or ""


def _ctx_perm_mode(ctx: Any) -> str | None:
    tpc = getattr(ctx, "tool_permission_context", None)
    if tpc is not None:
        return getattr(tpc, "mode", None)
    return None


def _ctx_transcript(ctx: Any) -> str:
    return getattr(ctx, "transcript_path", "") or ""


def _extract_last_assistant_text(messages: list) -> str | None:
    """提取最后一条 assistant 消息的文本内容。

    对应原版 executeStopHooks 的 getLastAssistantMessage(messages) +
    extractTextContent(content, '\\n'):content 为字符串则 strip;为 block 列表则
    取所有 text 块的 text 用 \\n 拼接后 strip。块同时支持 dict(从 JSONL load 回来)
    与 dataclass(运行时内存构造)双模式,与 compact 子系统 _btype/_bget 约定一致。
    无 assistant 消息或文本为空返回 None(to_dict 据此省略字段,对齐原版 undefined)。
    """
    for msg in reversed(messages):
        if getattr(msg, "type", None) != "assistant":
            continue
        content = msg.api_content() if hasattr(msg, "api_content") else None
        if isinstance(content, str):
            text = content.strip()
            return text or None
        if not isinstance(content, list):
            return None
        parts: list[str] = []
        for b in content:
            btype = b.get("type") if isinstance(b, dict) else getattr(b, "type", None)
            if btype != "text":
                continue
            t = b.get("text") if isinstance(b, dict) else getattr(b, "text", None)
            if t:
                parts.append(t)
        text = "\n".join(parts).strip()
        return text or None
    return None
