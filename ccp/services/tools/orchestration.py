"""工具执行编排。对应原版 src/services/tools/toolOrchestration.ts 的 runTools。

流程(对应原版工具调用链路 10 步):
1. findToolByName 查找工具
2. validateInput 输入校验  -> 失败返回 error tool_result
3. checkPermissions 规则匹配 -> deny 返回拒绝 tool_result
4. canUseTool 权限 UI(Ask 模式弹确认) -> deny 返回拒绝 tool_result
5. call() 执行,onProgress 实时更新 UI
6. mapToolResultToToolResultBlockParam 转 API 格式
7. 新消息追加到对话

批处理:连续 concurrency-safe(只读)工具并行执行;非并发安全串行执行。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, AsyncIterator

from ccp.Tool import Tool, Tools, ToolResult, ToolUseContext, find_tool_by_name
from ccp.permissions import PermissionResultAllow, PermissionResultDeny
from ccp.session.messages import (
    Message,
    ToolResultBlock,
    make_assistant_message,
    make_tool_result_message,
    tool_use_block,
)


@dataclass
class MessageUpdate:
    message: Message | None = None
    new_context: ToolUseContext | None = None
    # 该 tool_use 的最终结果(供上层收集)
    tool_use_id: str | None = None
    result_block: ToolResultBlock | None = None


async def run_tools(
    tool_use_messages: list,
    assistant_messages: list,
    can_use_tool,
    tool_use_context: ToolUseContext,
) -> AsyncIterator[MessageUpdate]:
    """执行一批 tool_use 块。对应原版 runTools。"""
    current_context = tool_use_context
    for batch in _partition_tool_calls(tool_use_messages, current_context):
        if batch.is_concurrency_safe and len(batch.blocks) > 1:
            # 并行执行只读批
            async for update in _run_concurrently(batch.blocks, assistant_messages, can_use_tool, current_context):
                yield update
        else:
            # 串行执行
            async for update in _run_serially(batch.blocks, assistant_messages, can_use_tool, current_context):
                if update.new_context is not None:
                    current_context = update.new_context
                yield update


@dataclass
class _Batch:
    is_concurrency_safe: bool
    blocks: list


def _partition_tool_calls(tool_use_messages: list, context: ToolUseContext) -> list[_Batch]:
    """分批:连续并发安全(只读)工具合并;非并发安全单独成批。对应原版 partitionToolCalls。"""
    batches: list[_Batch] = []
    tools: Tools = context.tools
    for tu in tool_use_messages:
        tool = find_tool_by_name(tools, tu.get("name", ""))
        try:
            is_safe = bool(tool and tool.is_concurrency_safe(tu.get("input", {})))
        except Exception:
            is_safe = False
        if is_safe and batches and batches[-1].is_concurrency_safe:
            batches[-1].blocks.append(tu)
        else:
            batches.append(_Batch(is_concurrency_safe=is_safe, blocks=[tu]))
    return batches


async def _run_serially(blocks, assistant_messages, can_use_tool, context) -> AsyncIterator[MessageUpdate]:
    for tu in blocks:
        async for update in _run_tool_use(tu, assistant_messages, can_use_tool, context):
            yield update


async def _run_concurrently(blocks, assistant_messages, can_use_tool, context) -> AsyncIterator[MessageUpdate]:
    """并行执行只读工具批。"""
    tasks = [_run_tool_use(tu, assistant_messages, can_use_tool, context) for tu in blocks]
    # 收集每个工具的所有 update
    results = await asyncio.gather(*[_collect(aiter) for aiter in tasks], return_exceptions=True)
    for res in results:
        if isinstance(res, Exception):
            yield MessageUpdate()
            continue
        for update in res:
            yield update


async def _collect(agen):
    out = []
    async for u in agen:
        out.append(u)
    return out


async def _run_tool_use(tool_use, assistant_messages, can_use_tool, context) -> AsyncIterator[MessageUpdate]:
    """执行单个 tool_use。对应原版 runToolUse。"""
    tool_use_id = tool_use.get("id", "")
    name = tool_use.get("name", "")
    raw_input = tool_use.get("input", {}) or {}

    tools: Tools = context.tools
    tool = find_tool_by_name(tools, name)

    # 1. 工具未找到
    if tool is None:
        result_block = ToolResultBlock(
            tool_use_id=tool_use_id,
            content=f"Tool '{name}' not found. Available tools: {', '.join(t.name for t in tools)}",
            is_error=True,
        )
        msg = make_tool_result_message(tool_use_id, result_block.content, is_error=True)
        yield MessageUpdate(message=msg, tool_use_id=tool_use_id, result_block=result_block)
        return

    # 2. 输入校验(含 backfill)
    try:
        tool.backfill_observable_input(raw_input)
    except Exception:
        pass
    validated, vresult = tool.validate_args(raw_input)
    if not vresult.result:
        err = vresult.message or "invalid input"
        result_block = ToolResultBlock(tool_use_id=tool_use_id, content=f"Invalid input: {err}", is_error=True)
        msg = make_tool_result_message(tool_use_id, err, is_error=True)
        yield MessageUpdate(message=msg, tool_use_id=tool_use_id, result_block=result_block)
        return
    args = validated or raw_input

    # 2.5. PreToolUse hooks(权限检查之前):可 deny/allow/ask/改写输入/阻断
    try:
        from ccp.services.hooks import execute_pre_tool_hooks
        pre_result = await execute_pre_tool_hooks(name, tool_use_id, args, context)
        if pre_result.blocking_error:
            content = f"PreToolUse:{name} hook error: {pre_result.blocking_error.blocking_error}"
            result_block = ToolResultBlock(tool_use_id=tool_use_id, content=content, is_error=True)
            msg = make_tool_result_message(tool_use_id, content, is_error=True)
            yield MessageUpdate(message=msg, tool_use_id=tool_use_id, result_block=result_block)
            return
        if pre_result.updated_input:
            args = pre_result.updated_input
        # hook permission_behavior:deny -> 跳过 can_use_tool 直接拒;allow -> 跳过
        hook_perm = pre_result.permission_behavior
    except Exception:
        hook_perm = None
    # 注入 hook additionalContext(若有)作为 system-reminder(由调用方通过 messages 处理,此处记入 extra)

    # 3 & 4. 权限检查 + 交互确认
    perm = _check_permissions(tool, args, context)
    denied = False
    if isinstance(perm, PermissionResultDeny):
        denied = True
        denial_msg = perm.message
        # N6 修复:达上限时用 warning 文案替换原始 deny content(对齐原版 reason 回流)
        warning = _record_denial(context, denial_msg)
        content = warning if warning else denial_msg
        result_block = ToolResultBlock(tool_use_id=tool_use_id, content=content, is_error=True)
        msg = make_tool_result_message(tool_use_id, content, is_error=True)
        yield MessageUpdate(message=msg, tool_use_id=tool_use_id, result_block=result_block)
        return

    # canUseTool 交互确认(Ask 模式);hook 已 allow/deny 则跳过
    if hook_perm == "deny":
        denial_msg = (pre_result.blocking_error.blocking_error if pre_result.blocking_error else "denied by PreToolUse hook")
        # N6 修复:达上限时用 warning 文案替换原始 deny content
        warning = _record_denial(context, denial_msg)
        content = warning if warning else denial_msg
        result_block = ToolResultBlock(tool_use_id=tool_use_id, content=content, is_error=True)
        msg = make_tool_result_message(tool_use_id, content, is_error=True)
        yield MessageUpdate(message=msg, tool_use_id=tool_use_id, result_block=result_block)
        return
    if hook_perm != "allow" and can_use_tool is not None:
        try:
            decision = await _invoke_can_use_tool(can_use_tool, tool, args, context, perm)
        except Exception as e:  # noqa: BLE001
            decision = ("deny", f"Permission check error: {e}")
        if decision[0] == "deny":
            denied = True
            denial_msg = decision[1] or "denied"
            # N6 修复:达上限时用 warning 文案替换原始 deny content
            warning = _record_denial(context, denial_msg)
            content = warning if warning else denial_msg
            result_block = ToolResultBlock(tool_use_id=tool_use_id, content=content, is_error=True)
            msg = make_tool_result_message(tool_use_id, content, is_error=True)
            yield MessageUpdate(message=msg, tool_use_id=tool_use_id, result_block=result_block)
            return
        # allow 可改写输入
        if decision[0] == "allow" and isinstance(decision, tuple) and len(decision) > 2 and decision[2]:
            args = decision[2]

    # 5. 执行
    parent_msg = assistant_messages[-1] if assistant_messages else None
    try:
        result = await tool.call(args, context, can_use_tool, parent_msg, on_progress=None)
    except Exception as e:  # noqa: BLE001
        result = ToolResult(data=f"Tool execution error: {e}")

    # 成功 -> 记录成功(consecutive 清零)
    _record_success(context)

    # 6. 映射为 tool_result block
    content, is_error = _map_tool_result(tool, result)
    # 6.5. PostToolUse hooks:可注入 additionalContext / 替换 MCP 工具输出 / 阻断反馈
    try:
        from ccp.services.hooks import execute_post_tool_hooks
        post_result = await execute_post_tool_hooks(name, tool_use_id, args, result.data, context)
        if post_result.additional_contexts:
            content = (content + "\n\n" + "\n".join(post_result.additional_contexts)
                       if isinstance(content, str) else content)
        if post_result.updated_mcp_tool_output is not None and getattr(tool, "is_mcp", False):
            content = str(post_result.updated_mcp_tool_output)
    except Exception:
        pass
    result_block = ToolResultBlock(tool_use_id=tool_use_id, content=content, is_error=is_error)
    msg = make_tool_result_message(tool_use_id, content, is_error=is_error)
    yield MessageUpdate(message=msg, tool_use_id=tool_use_id, result_block=result_block)


def _record_denial(context: ToolUseContext, denial_msg: str) -> str | None:
    """记录一次拒绝;达上限返回强制改策略文案供调用方拼入 tool_result。对应原版 recordDenial + handleDenialLimitExceeded。

    N6 修复:原实现把 warning 文案重新赋值给局部 denial_msg 后返回 None,调用方早已用
    原始 denial_msg 构造 tool_result 并 yield,warning 被静默丢弃(死代码),模型永远看不到
    "连续 N 次被拒"的引导。改为返回 warning 文案(达上限)或 None(未达);调用方在达上限时
    用 warning 替换原始 deny content(对齐原版 handleDenialLimitExceeded 返回 PermissionDecision
    其 reason 携带 `${warning}\\n\\nLatest blocked action: ${reason}` 回流到调用方展示)。
    """
    from ccp.utils.permissions.denial_tracking import (
        DENIAL_WORKAROUND_GUIDANCE,
        denial_warning_message,
        should_fallback_to_prompting,
    )

    state = getattr(context, "local_denial_tracking", None)
    if state is None:
        return None
    state.consecutive_denials += 1
    state.total_denials += 1
    if should_fallback_to_prompting(state):
        # headless -> 抛中止;否则返回 warning 文案供调用方拼入 tool_result
        if getattr(context, "is_non_interactive_session", False):
            raise _AbortDenials(denial_warning_message(state))
        # 命中 total 上限则清零(对应原版 hit total 重置)
        if state.total_denials >= 20:
            state.total_denials = 0
            state.consecutive_denials = 0
        return f"{denial_warning_message(state)}\n\nLatest blocked action: {denial_msg}\n{DENIAL_WORKAROUND_GUIDANCE}"
    return None


class _AbortDenials(Exception):
    """headless 模式 denial 上限中止。对应原版 AbortError。"""


def _record_success(context: ToolUseContext) -> None:
    state = getattr(context, "local_denial_tracking", None)
    if state is None:
        return
    state.consecutive_denials = 0


def _check_permissions(tool: Tool, args: dict, context: ToolUseContext):
    """权限规则匹配。先工具自带 checkPermissions,再通用规则引擎。

    M10:工具返回 passthrough(无意见)与 allow(明确放行)都继续走通用规则引擎。
    仅 deny/ask 短路。"""
    try:
        perm = tool.check_permissions(args, context)
        if perm is not None and perm.behavior not in ("allow", "passthrough"):
            return perm
    except Exception:
        pass
    # 通用规则引擎(P1 简化:由 permissions 模块裁决)
    from ccp.permissions.permissions import check_tool_permission

    return check_tool_permission(tool, args, context)


def _map_tool_result(tool: Tool, result: ToolResult) -> tuple:
    """把 ToolResult 转成 API tool_result content。对应原版 mapToolResultToToolResultBlockParam。"""
    data = result.data
    is_error = False
    if isinstance(data, dict) and data.get("type") == "image":
        # 图片结果
        return [data], False
    if isinstance(data, list):
        # 已是内容块列表
        return data, False
    text = "" if data is None else str(data)
    # 空结果
    if not text.strip():
        text = "[tool completed with no output]"
    if text.startswith("Error") or text.startswith("[Error") or "failed" in text.lower()[:20]:
        is_error = text.lower().startswith("error") or "[error" in text.lower()
    return text, is_error


async def _invoke_can_use_tool(can_use_tool, tool, args, context, perm):
    """调用权限确认回调。返回 (decision, message, updated_input|None)。"""
    import inspect

    try:
        if inspect.iscoroutinefunction(can_use_tool):
            res = await can_use_tool(tool, args, context, perm)
        else:
            res = can_use_tool(tool, args, context, perm)
    except TypeError as e:
        # 回调签名不兼容(标准为 (tool, args, context, perm))。安全默认 fail-closed:
        # 拒绝,绝不放行。(原逻辑无脑 return ("allow", None, None) 是安全漏洞--
        # extract_memories 的 3 参同步回调即由此绕过裁剪闸,见 Problem.md P5-2。)
        return ("deny", f"Permission callback signature incompatible: {e}", None)
    except Exception as e:
        # RB-2 修复:原仅 catch TypeError,其他异常(ValueError/AttributeError 等)冒泡
        # 至调用方。回调异常应 fail-closed 而非冒泡致整个工具轮崩溃。
        return ("deny", f"Permission callback raised: {e}", None)
    # 解析返回:可能是 dict {behavior,...} 或 tuple 或 PermissionResult
    if isinstance(res, dict):
        behavior = res.get("behavior", "allow")
        return (behavior, res.get("message"), res.get("updatedInput"))
    if isinstance(res, PermissionResultAllow):
        return ("allow", res.message, res.updated_input)
    if isinstance(res, PermissionResultDeny):
        return ("deny", res.message, None)
    if isinstance(res, tuple):
        return res
    if res is False:
        return ("deny", "denied by user", None)
    # RB-2 修复:原兜底 return ("allow", None, None) 对任何非常规真值返回(如 res is True、
    # 意外对象)fail-open。回调应返回规范 PermissionResult;未识别返回按 fail-closed 拒绝。
    return ("deny", f"Permission callback returned unrecognized value: {res!r}", None)
