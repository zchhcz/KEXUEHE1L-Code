"""Sleep 工具。对应原版 packages/builtin-tools/src/tools/SleepTool/。

等待指定时长,可被用户中断。优先于 Bash(sleep) - 不占 shell 进程。
- 每 500ms 轮询中断信号 / 队列
- interrupt_behavior='cancel'(中断即取消)
"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import SLEEP_TOOL_NAME

# 对应原版 TICK_TAG(src/constants/xml.ts 的周期性 check-in 标签)
TICK_TAG = "tick"
WAKE_CHECK_INTERVAL_MS = 500


class SleepInput(BaseModel):
    duration_seconds: int = Field(..., description="How long to sleep in seconds. Can be interrupted by the user at any time.")


_SLEEP_PROMPT = (
    "Wait for a specified duration. The user can interrupt the sleep at any time.\n\n"
    "Use this when the user tells you to sleep or rest, when you have nothing to do, or when you're waiting for something.\n\n"
    f"You may receive <{TICK_TAG}> prompts - these are periodic check-ins. Look for useful work to do before sleeping.\n\n"
    "You can call this concurrently with other tools - it won't interfere with them.\n\n"
    "Prefer this over `Bash(sleep ...)` - it doesn't hold a shell process.\n\n"
    "Each wake-up costs an API call, but the prompt cache expires after 5 minutes of inactivity - balance accordingly."
)


class SleepTool(Tool):
    name = SLEEP_TOOL_NAME
    search_hint = "wait pause sleep rest idle duration timer"
    max_result_size_chars = 1_000
    strict = True
    input_schema = SleepInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Wait for a specified duration"

    async def prompt(self) -> str:
        return _SLEEP_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return True

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    def interrupt_behavior(self) -> str:
        return "cancel"

    def validate_input(self, input_: dict) -> ValidationResult:
        dur = (input_ or {}).get("duration_seconds")
        if dur is None or dur < 0:
            return ValidationResult.fail("duration_seconds must be a non-negative number")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        duration = args["duration_seconds"]

        # 中断信号已触发则立即返回
        if _aborted(context):
            return ToolResult(data="Sleep interrupted after 0s")

        try:
            await _sleep_with_interrupt(duration, context)
            return ToolResult(data=f"Slept for {duration}s")
        except _SleepInterrupted:
            # channel 消息唤醒:返回消息内容供模型见(对应原版 hasCommandsInQueue 唤醒)
            msgs = _drain_channel_messages()
            if msgs:
                joined = "\n".join(msgs)
                return ToolResult(data=f"Sleep interrupted by channel message:\n{joined}")
            return ToolResult(data=f"Sleep interrupted after {duration}s")


class _SleepInterrupted(Exception):
    pass


async def _sleep_with_interrupt(duration: int, context: ToolUseContext) -> None:
    """睡 duration 秒,期间轮询中断信号 + channel 消息队列。对应原版 SleepTool.call。

    原版 SleepTool 每 500ms 轮询 hasCommandsInQueue():channel 消息入队时唤醒,
    模型见 <channel> 标签决定回复。端口对齐:检查 ChannelDispatcher.has_channel_messages。"""
    # L1 修复:get_event_loop() 在 3.14 已弃用(非 running 场景);协程内必有 running loop
    loop = asyncio.get_running_loop()
    deadline = loop.time() + duration
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return
            # 每次最多睡 WAKE_CHECK_INTERVAL_MS,然后检查中断 / channel 消息
            wait = min(remaining, WAKE_CHECK_INTERVAL_MS / 1000)
            await asyncio.sleep(wait)
            if _aborted(context):
                raise _SleepInterrupted()
            # channel 消息唤醒(对应原版 hasCommandsInQueue)
            if _has_channel_messages():
                raise _SleepInterrupted()
    except asyncio.CancelledError:
        raise _SleepInterrupted()


def _has_channel_messages() -> bool:
    """检查 ChannelDispatcher 是否有待处理消息。channels 未启用时返 False。"""
    try:
        from ccp.services.channels import get_channel_dispatcher, is_channels_enabled

        if not is_channels_enabled():
            return False
        return get_channel_dispatcher().has_channel_messages()
    except Exception:
        return False


def _drain_channel_messages() -> list[str]:
    """取出待处理 channel 消息(唤醒后注入会话)。失败返空。"""
    try:
        from ccp.services.channels import get_channel_dispatcher, is_channels_enabled

        if not is_channels_enabled():
            return []
        return get_channel_dispatcher().drain_channel_messages()
    except Exception:
        return []


def _aborted(context: ToolUseContext) -> bool:
    sig = getattr(context, "abort_controller", None)
    if sig is None:
        return False
    if hasattr(sig, "is_set"):
        return sig.is_set()
    if hasattr(sig, "isCancelled"):
        return sig.isCancelled()
    return False
