"""prompt / agent hook 的模型调用执行器。

对应原版 src/utils/hooks/execPromptHook.ts + execAgentHook.ts。

端口适配(对齐 Process.md 既定路线,详见 prompt_helpers.py 模块文档):
- prompt hook:单轮流式调用收集文本(同 compact.stream_compact_summary 模式)+ JSON 解析。
  对应原版 queryModelWithoutStreaming(outputFormat: json_schema)。
- agent hook:spawn_subagent 多轮带工具 + prompt 后缀要求 JSON + 文本解析。
  对应原版 query() + StructuredOutputTool + Stop function-hook 强制 + attachment 捕获。
  端口无 SyntheticOutputTool/session function-hook,改用 prompt-suffix+文本解析(语义等价,
  workflow.py 已验证可用)。
"""

from __future__ import annotations

import asyncio
from typing import Any

from ccp.services.hooks.prompt_helpers import (
    HOOK_RESPONSE_SCHEMA,
    add_arguments_to_prompt,
    extract_json_object,
    validate_hook_response,
)
from ccp.services.hooks.types import AggregatedHookResult, HookBlockingError, HookCommand, HookInput

# 递归防护计数器:agent hook 子 agent 跑 query() 循环,其 Stop hook 会再次触发 agent hook
# -> 无限递归。原版靠"捕获 structured output 即 abort 信号"截断;端口 text-parse 方案用
# 此计数器:exec_agent_hook 进入 +=1,execute_hooks 见 depth>0 且 type in (prompt,agent)
# 跳过。单线程 event loop 下安全;并发顶层 agent hook(depth 1->2)任一子 agent Stop hook
# 见 depth>0 跳过,各自结束回 0(详见 Process.md 第二十四轮)。
_hook_agent_depth = 0


def _hook_model(hook: HookCommand, context: Any) -> str:
    """解析 hook 用的模型:hook.model 优先,否则小快模型(第三方降级)。"""
    from ccp.utils.model import get_small_fast_model

    if hook.model:
        return hook.model
    client_config = getattr(context, "client_config", None)
    return get_small_fast_model(client_config)


# ============================================================================
# execPromptHook  (对应原版 execPromptHook)
# ============================================================================
PROMPT_HOOK_SYSTEM = (
    "You are evaluating a hook in KEXUEHE1LCode.\n\n"
    "Your response must be a JSON object matching one of the following schemas:\n"
    '1. If the condition is met, return: {"ok": true}\n'
    '2. If the condition is not met, return: {"ok": false, "reason": "Reason for why it is not met"}'
)


async def exec_prompt_hook(
    hook: HookCommand,
    hook_input: HookInput,
    json_input: str,
    *,
    context: Any = None,
    messages: list | None = None,
    signal: Any = None,
) -> AggregatedHookResult:
    """单轮模型调用判定 hook 条件。对应原版 execPromptHook。

    返回:ok=True->success;ok=False->blocking+prevent_continuation+stop_reason(对齐原版 prompt hook);
    非 JSON/schema 校验失败->non_blocking_error;超时/取消->cancelled;异常->non_blocking_error。
    """
    from ccp.api import claude as api
    from ccp.session.messages import make_user_message

    processed = add_arguments_to_prompt(hook.prompt or "", json_input)
    user_msg = make_user_message(processed)
    # 原版:messages 提供则前置对话历史(供 hook 检查上下文)
    query_messages = [*messages, user_msg] if messages else [user_msg]

    client_config = getattr(context, "client_config", None)
    if client_config is None:
        return AggregatedHookResult(
            outcome="non_blocking_error",
            system_message="prompt hook missing client_config (no toolUseContext)",
        )
    model = _hook_model(hook, context)
    hook_timeout = hook.timeout if hook.timeout else 30  # 原版默认 30s

    text_parts: list[str] = []
    try:
        async def _stream():
            async for event in api.query_model_with_streaming(
                client_config=client_config,
                messages=query_messages,
                system_prompt=[PROMPT_HOOK_SYSTEM],
                thinking_config={"type": "disabled"},
                tools=(),
                model=model,
                options={"isAgenticQuery": False},
                enable_prompt_caching=False,
            ):
                etype = event.get("type")
                if etype == "content_block_delta":
                    delta = event.get("delta", {})
                    if delta.get("type") == "text_delta":
                        text_parts.append(delta.get("text", ""))
                elif etype == "error":
                    err = event.get("error", {})
                    raise RuntimeError(err.get("message", "model query error"))

        await asyncio.wait_for(_stream(), timeout=hook_timeout)
    except asyncio.TimeoutError:
        return AggregatedHookResult(outcome="cancelled", system_message="prompt hook timed out")
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        # 取消(abort signal)归 cancelled;其他异常归 non_blocking_error
        if signal is not None and getattr(signal, "is_set", lambda: False)():
            return AggregatedHookResult(outcome="cancelled")
        return AggregatedHookResult(
            outcome="non_blocking_error",
            system_message=f"prompt hook model query failed: {e}",
        )

    full = "".join(text_parts).strip()
    parsed = extract_json_object(full)
    if parsed is None:
        return AggregatedHookResult(
            outcome="non_blocking_error",
            system_message=f"prompt hook: JSON validation failed: {full[:200]}",
        )
    validated = validate_hook_response(parsed)
    if validated is None:
        return AggregatedHookResult(
            outcome="non_blocking_error",
            system_message=f"prompt hook: schema validation failed: {full[:200]}",
        )

    if not validated["ok"]:
        reason = validated.get("reason") or "condition not met"
        return AggregatedHookResult(
            outcome="blocking",
            blocking_error=HookBlockingError(
                blocking_error=f"Prompt hook condition was not met: {reason}",
                command=hook.prompt or "",
            ),
            prevent_continuation=True,
            stop_reason=reason,
        )
    return AggregatedHookResult(outcome="success")


# ============================================================================
# execAgentHook  (对应原版 execAgentHook)
# ============================================================================
AGENT_HOOK_SYSTEM = (
    "You are verifying a stop condition in KEXUEHE1LCode. Your task is to verify that "
    "the agent completed the given plan.{transcript}\n"
    "You can read the transcript file to analyze the conversation history if needed.\n\n"
    "Use the available tools to inspect the codebase and verify the condition.\n"
    "Use as few steps as possible - be efficient and direct.\n\n"
    "When done, return your result as a JSON object with:\n"
    "- ok: true if the condition is met\n"
    "- ok: false with reason if the condition is not met"
)


async def exec_agent_hook(
    hook: HookCommand,
    hook_input: HookInput,
    json_input: str,
    *,
    context: Any = None,
    messages: list | None = None,
    signal: Any = None,
) -> AggregatedHookResult:
    """多轮带工具的 agent 验证 hook 条件。对应原版 execAgentHook。

    用 spawn_subagent 跑子 agent(原版用 query() 多轮);prompt 后缀要求返回
    {ok,reason} JSON;report 文本经 extract_json_object+validate_hook_response 解析。
    递归防护:_hook_agent_depth 计数器(模块级),子 agent 的 Stop hook 见 depth>0 跳过。
    """
    global _hook_agent_depth

    runner = getattr(context, "agent_runner", None)
    if runner is None:
        return AggregatedHookResult(
            outcome="non_blocking_error",
            system_message="agent hook missing agent_runner (no toolUseContext)",
        )

    processed = add_arguments_to_prompt(hook.prompt or "", json_input)
    transcript_path = getattr(context, "transcript_path", "") or ""
    transcript = (
        f" The conversation transcript is available at: {transcript_path}\n" if transcript_path else ""
    )
    system_prompt = AGENT_HOOK_SYSTEM.format(transcript=transcript)
    # prompt 后缀要求 JSON(复用 workflow _make_run_agent 的 schema-suffix 写法)
    import json as _json

    full_prompt = (
        processed
        + "\n\nYour final output MUST be a single JSON object matching this schema "
        f"(return ONLY the JSON, no prose, no markdown fences):\n{_json.dumps(HOOK_RESPONSE_SCHEMA, ensure_ascii=False)}"
    )

    model = _hook_model(hook, context)
    hook_timeout = hook.timeout if hook.timeout else 60  # 原版默认 60s
    MAX_AGENT_TURNS = 50  # 原版 MAX_AGENT_TURNS

    _hook_agent_depth += 1
    try:
        report = await asyncio.wait_for(
            runner(
                prompt=full_prompt,
                model=model,
                run_in_background=False,
                parent_context=None,  # 原版 agentMessages=[userMessage],fresh 起步不继承父历史
                max_turns=MAX_AGENT_TURNS,
                system_prompt=system_prompt,
            ),
            timeout=hook_timeout,
        )
    except asyncio.TimeoutError:
        return AggregatedHookResult(outcome="cancelled", system_message="agent hook timed out")
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        if signal is not None and getattr(signal, "is_set", lambda: False)():
            return AggregatedHookResult(outcome="cancelled")
        return AggregatedHookResult(
            outcome="non_blocking_error",
            system_message=f"agent hook execution error: {e}",
        )
    finally:
        _hook_agent_depth -= 1

    # 无输出(原版 hitMaxTurns / 无 structured output 均 cancelled,不报错)
    if report is None:
        return AggregatedHookResult(outcome="cancelled", system_message="agent hook produced no output")

    text = str(report)
    parsed = extract_json_object(text)
    if parsed is None:
        # 原版:agent 未返回 structured output -> cancelled(不 surface 错误)
        return AggregatedHookResult(outcome="cancelled")
    validated = validate_hook_response(parsed)
    if validated is None:
        return AggregatedHookResult(outcome="cancelled")

    if not validated["ok"]:
        reason = validated.get("reason") or "condition not met"
        # 原版 agent hook:blocking 但不置 prevent_continuation/stop_reason(与 prompt hook 区分)
        return AggregatedHookResult(
            outcome="blocking",
            blocking_error=HookBlockingError(
                blocking_error=f"Agent hook condition was not met: {reason}",
                command=hook.prompt or "",
            ),
        )
    return AggregatedHookResult(outcome="success")
