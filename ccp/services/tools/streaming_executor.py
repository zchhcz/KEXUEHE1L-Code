"""流式工具执行器。对应原版 src/services/tools/StreamingToolExecutor.ts。

在工具调用随流到达时即开始执行(并发安全工具可并行),结果按接收顺序缓冲后产出。
- 并发安全(只读)工具可与同类并行
- 非并发工具独占执行(互斥)
- Bash 出错级联取消同批其他工具
- 进度消息立即产出,不等待工具完成
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import AsyncIterator

from ccp.Tool import Tool, Tools, ToolUseContext, find_tool_by_name
from ccp.permissions import PermissionResultDeny
from ccp.services.tools.orchestration import MessageUpdate, _run_tool_use
from ccp.session.messages import Message, make_tool_result_message
from ccp.constants.tools import BASH_TOOL_NAME

ToolStatus = str  # 'queued' | 'executing' | 'completed' | 'yielded'


@dataclass
class _TrackedTool:
    id: str
    block: dict  # tool_use block
    assistant_message: Message | None
    status: ToolStatus = "queued"
    is_concurrency_safe: bool = False
    promise: asyncio.Future | None = None
    results: list[Message] = field(default_factory=list)
    pending_progress: list[Message] = field(default_factory=list)
    context_modifiers: list = field(default_factory=list)


class StreamingToolExecutor:
    """对应原版 StreamingToolExecutor。随流到达即执行工具,带并发控制。"""

    def __init__(self, tool_definitions: Tools, can_use_tool, tool_use_context: ToolUseContext):
        self.tool_definitions = tool_definitions
        self.can_use_tool = can_use_tool
        self.tool_use_context = tool_use_context
        self.tools: list[_TrackedTool] = []
        self.has_errored = False
        self.errored_tool_description = ""
        self.discarded = False
        self._progress_event = asyncio.Event()

    def discard(self) -> None:
        """丢弃所有待处理工具(流式降级时调用)。"""
        self.discarded = True
        self.tools.clear()
        self._progress_event.set()

    def add_tool(self, block: dict, assistant_message: Message | None) -> None:
        """添加一个 tool_use 到队列。执行由 get_remaining_results 驱动。"""
        tool_id = block.get("id", "")
        name = block.get("name", "")
        tool_def = find_tool_by_name(self.tool_definitions, name)
        if tool_def is None:
            # 工具不存在:直接合成错误结果
            err = f"Error: No such tool available: {name}"
            tracked = _TrackedTool(
                id=tool_id, block=block, assistant_message=assistant_message,
                status="completed", is_concurrency_safe=True,
                results=[make_tool_result_message(tool_id, err, is_error=True)],
            )
            self.tools.append(tracked)
            return

        try:
            is_safe = bool(tool_def.is_concurrency_safe(block.get("input", {})))
        except Exception:
            is_safe = False
        tracked = _TrackedTool(
            id=tool_id, block=block, assistant_message=assistant_message,
            status="queued", is_concurrency_safe=is_safe,
        )
        self.tools.append(tracked)

    def _can_execute_tool(self, is_concurrency_safe: bool) -> bool:
        executing = [t for t in self.tools if t.status == "executing"]
        if not executing:
            return True
        return is_concurrency_safe and all(t.is_concurrency_safe for t in executing)

    async def _process_queue(self) -> None:
        """启动所有可执行的 queued 工具(并发安全的并行启动)。"""
        for tool in self.tools:
            if tool.status != "queued":
                continue
            if self._can_execute_tool(tool.is_concurrency_safe):
                await self._execute_tool(tool)
            else:
                # 非并发工具必须等:停止处理后续
                if not tool.is_concurrency_safe:
                    break

    async def _execute_tool(self, tool: _TrackedTool) -> None:
        """启动工具执行(返回后工具在后台跑)。"""
        tool.status = "executing"
        tool.promise = asyncio.create_task(self._collect_results(tool))

    async def _collect_results(self, tool: _TrackedTool) -> None:
        """执行单个工具并收集结果。对应原版 collectResults。"""
        # 已被错误/中断取消 -> 合成错误
        reason = self._get_abort_reason(tool)
        if reason:
            tool.results = [self._synthetic_error(tool, reason)]
            tool.status = "completed"
            return

        messages: list[Message] = []
        this_tool_errored = False
        async for update in _run_tool_use(
            tool.block, [tool.assistant_message] if tool.assistant_message else [],
            self.can_use_tool, self.tool_use_context,
        ):
            reason = self._get_abort_reason(tool)
            if reason and not this_tool_errored:
                messages.append(self._synthetic_error(tool, reason))
                break
            if update.message is not None:
                # 进度消息立即入 pending_progress
                if getattr(update.message, "type", None) == "progress":
                    tool.pending_progress.append(update.message)
                    self._progress_event.set()
                else:
                    messages.append(update.message)
            # 检测错误结果:Bash 出错级联取消同批
            if self._is_error_result(update.message):
                this_tool_errored = True
                if tool.block.get("name") == BASH_TOOL_NAME:
                    self.has_errored = True
                    self.errored_tool_description = self._tool_description(tool)
                    # 标记其余 queued/executing 工具将被合成取消
        tool.results = messages
        tool.status = "completed"

    def _is_error_result(self, message: Message | None) -> bool:
        if message is None:
            return False
        content = message.message.get("content") if hasattr(message, "message") else None
        if not isinstance(content, list):
            return False
        return any(isinstance(b, dict) and b.get("type") == "tool_result" and b.get("is_error") for b in content)

    def _tool_description(self, tool: _TrackedTool) -> str:
        inp = tool.block.get("input", {}) or {}
        summary = inp.get("command") or inp.get("file_path") or inp.get("pattern") or ""
        if isinstance(summary, str) and summary:
            trunc = summary[:40] + "…" if len(summary) > 40 else summary
            return f"{tool.block.get('name', '')}({trunc})"
        return tool.block.get("name", "")

    def _get_abort_reason(self, tool: _TrackedTool) -> str | None:
        """为何应取消该工具。对应原版 getAbortReason。"""
        if self.discarded:
            return "streaming_fallback"
        if self.has_errored:
            return "sibling_error"
        sig = getattr(self.tool_use_context, "abort_controller", None)
        if sig is not None and hasattr(sig, "is_set") and sig.is_set():
            return "user_interrupted"
        return None

    def _synthetic_error(self, tool: _TrackedTool, reason: str) -> Message:
        if reason == "user_interrupted":
            msg = "User rejected tool use"
        elif reason == "streaming_fallback":
            msg = "Error: Streaming fallback - tool execution discarded"
        else:  # sibling_error
            desc = self.errored_tool_description
            msg = f"Cancelled: parallel tool call {desc} errored" if desc else "Cancelled: parallel tool call errored"
        return make_tool_result_message(tool.id, msg, is_error=True)

    def get_completed_results(self):
        """产出已完成但未产出的结果(保持顺序)。对应原版 getCompletedResults。"""
        if self.discarded:
            return
        for tool in self.tools:
            # 进度消息总是立即产出
            while tool.pending_progress:
                yield MessageUpdate(message=tool.pending_progress.pop(0), new_context=self.tool_use_context)
            if tool.status == "yielded":
                continue
            if tool.status == "completed" and tool.results:
                tool.status = "yielded"
                for message in tool.results:
                    yield MessageUpdate(message=message, new_context=self.tool_use_context)
            elif tool.status == "executing" and not tool.is_concurrency_safe:
                # 非并发工具执行中:阻塞后续产出以保序
                break

    def has_unfinished_tools(self) -> bool:
        return any(t.status in ("queued", "executing") for t in self.tools)

    def has_executing_tools(self) -> bool:
        return any(t.status == "executing" for t in self.tools)

    def has_completed_results(self) -> bool:
        return any(t.status == "completed" and t.results for t in self.tools)

    def has_pending_progress(self) -> bool:
        return any(t.pending_progress for t in self.tools)

    async def cancel_pending(self) -> None:
        """取消所有仍在执行的工具任务(消费者提前退出 / 查询中止时调用)。

        避免后台 tool task 泄漏--run_tools_streaming 的 async generator 被消费者
        中途放弃时(如 query() 退出),Python 经 GeneratorExit 触发其 finally 调用本方法,
        取消尚未完成的 _collect_results 任务(见 Problem.md Q3)。"""
        cancelled: list[asyncio.Future] = []
        for tool in self.tools:
            if tool.status == "executing" and tool.promise is not None and not tool.promise.done():
                tool.promise.cancel()
                cancelled.append(tool.promise)
        for p in cancelled:
            try:
                await p
            except (asyncio.CancelledError, Exception):
                pass

    async def get_remaining_results(self) -> AsyncIterator[MessageUpdate]:
        """等待剩余工具完成并产出结果。对应原版 getRemainingResults。"""
        while self.has_unfinished_tools():
            await self._process_queue()
            for result in self.get_completed_results():
                yield result
            # 仍有执行中工具但无完成结果:等待任一完成或进度可用
            if self.has_executing_tools() and not self.has_completed_results() and not self.has_pending_progress():
                executing = [t.promise for t in self.tools if t.status == "executing" and t.promise is not None]
                if executing:
                    self._progress_event.clear()
                    progress_task = asyncio.create_task(self._progress_event.wait())
                    try:
                        await asyncio.wait(set(executing) | {progress_task}, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        if not progress_task.done():
                            progress_task.cancel()
        for result in self.get_completed_results():
            yield result


async def run_tools_streaming(
    tool_use_messages: list,
    assistant_messages: list,
    can_use_tool,
    tool_use_context: ToolUseContext,
) -> AsyncIterator[MessageUpdate]:
    """用 StreamingToolExecutor 执行一批 tool_use(全量输入,带并发/进度/保序)。

    与 run_tools 同签名同契约,但走流式执行器:
    - 并发安全工具并行;非并发串行
    - 进度消息立即产出
    - Bash 错误级联取消同批
    """
    executor = StreamingToolExecutor(
        tool_use_context.tools, can_use_tool, tool_use_context,
    )
    parent = assistant_messages[-1] if assistant_messages else None
    for tu in tool_use_messages:
        executor.add_tool(tu, parent)
    try:
        async for update in executor.get_remaining_results():
            yield update
    finally:
        # 消费者中途退出(query() 结束/异常):取消仍在执行的工具任务,防泄漏(Problem.md Q3)
        await executor.cancel_pending()
