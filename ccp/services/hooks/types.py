"""Hooks 类型。对应原版 src/schemas/hooks.ts + src/entrypoints/sdk/coreSchemas.ts (HOOK_EVENTS)
+ src/types/hooks.ts (HookResult/AggregatedHookResult)。

P4 实装 8 事件:PreToolUse / PostToolUse / Stop / UserPromptSubmit / SessionStart /
SessionEnd / PreCompact / PostCompact;其余定义常量但 runner 路径通用。
hook 类型:command(shell 子进程) + http(httpx POST) + prompt/agent(模型调用,
第二十四轮实装,见 model_hook.py)。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# 27 事件(对应原版 HOOK_EVENTS)
HOOK_EVENTS: tuple[str, ...] = (
    "PreToolUse", "PostToolUse", "PostToolUseFailure", "Notification",
    "UserPromptSubmit", "SessionStart", "SessionEnd", "Stop", "StopFailure",
    "SubagentStart", "SubagentStop", "PreCompact", "PostCompact",
    "PermissionRequest", "PermissionDenied", "Setup", "TeammateIdle",
    "TaskCreated", "TaskCompleted", "Elicitation", "ElicitationResult",
    "ConfigChange", "WorktreeCreate", "WorktreeRemove", "InstructionsLoaded",
    "CwdChanged", "FileChanged",
)

# P4 实装的事件
IMPLEMENTED_HOOK_EVENTS: tuple[str, ...] = (
    "PreToolUse", "PostToolUse", "Stop", "UserPromptSubmit",
    "SessionStart", "SessionEnd", "PreCompact", "PostCompact",
)

# 默认 hook 超时(对应原版 TOOL_HOOK_EXECUTION_TIMEOUT_MS)
TOOL_HOOK_EXECUTION_TIMEOUT_MS = 10 * 60 * 1000  # 10 min
# SessionEnd hook 紧凑超时(对应原版 SESSION_END_HOOK_TIMEOUT_MS_DEFAULT)
SESSION_END_HOOK_TIMEOUT_MS_DEFAULT = 1500


@dataclass
class HookCommand:
    """单个 hook 定义。对应原版 HookCommand(discriminatedUnion by type)。"""
    type: str  # "command" | "http" | "prompt" | "agent"
    # command
    command: str | None = None
    shell: str | None = None  # "bash" | "powershell"
    # http
    url: str | None = None
    headers: dict | None = None
    allowed_env_vars: list[str] | None = None
    # prompt / agent
    prompt: str | None = None
    model: str | None = None
    # 公共
    if_condition: str | None = None  # permission rule 语法过滤(如 "Bash(git *)")
    timeout: int | None = None  # 秒
    status_message: str | None = None
    once: bool = False
    async_: bool = False
    async_rewake: bool = False


@dataclass
class HookMatcher:
    """matcher + hooks。对应原版 HookMatcher。"""
    matcher: str | None = None
    hooks: list[HookCommand] = field(default_factory=list)


@dataclass
class HookInput:
    """hook 输入(序列化为 JSON 传给 command/http)。对应原版 HookInput。"""
    hook_event_name: str
    session_id: str = ""
    transcript_path: str = ""
    cwd: str = ""
    permission_mode: str | None = None
    agent_id: str | None = None
    agent_type: str | None = None
    # 事件特有
    tool_name: str | None = None
    tool_input: dict | None = None
    tool_response: Any = None
    tool_use_id: str | None = None
    source: str | None = None  # SessionStart
    reason: str | None = None  # SessionEnd / Stop
    trigger: str | None = None  # PreCompact/PostCompact/Setup
    notification_type: str | None = None
    custom_instructions: str | None = None
    # Stop / SubagentStop(对应原版 StopHookInput)。
    # N8 修复:原 HookInput 缺这两字段,Stop hook 收不到模型最终输出也无法感知递归。
    # last_assistant_message:最后一条 assistant 消息文本(供 hook 检查模型输出);None 时
    #   to_dict() 的 `v is not None` 过滤会省略(对齐原版 lastAssistantText 为 undefined 时 JSON 省略)。
    # stop_hook_active:None=非 Stop 事件(省略,对齐原版 base input 不含此字段);
    #   False/True=Stop 事件显式传(对齐原版 StopHookInput 总含 stop_hook_active),True 表示
    #   本次 Stop 因上一轮 Stop hook blocking 而触发,供 cooperative hook 避免无限递归。
    last_assistant_message: str | None = None
    stop_hook_active: bool | None = None

    def to_dict(self) -> dict:
        """序列化为 JSON(对应原版 jsonStringify(hookInput))。"""
        d = {k: v for k, v in self.__dict__.items() if v is not None}
        return d


@dataclass
class HookBlockingError:
    blocking_error: str
    command: str


@dataclass
class AggregatedHookResult:
    """聚合 hook 结果。对应原版 AggregatedHookResult。"""
    message: Any = None  # 注入会话的消息
    system_message: str | None = None
    blocking_error: HookBlockingError | None = None
    prevent_continuation: bool = False
    stop_reason: str | None = None
    permission_behavior: str | None = None  # "allow" | "deny" | "ask" | "passthrough"
    hook_permission_decision_reason: str | None = None
    additional_contexts: list[str] = field(default_factory=list)
    updated_input: dict | None = None
    updated_mcp_tool_output: Any = None
    outcome: str = "success"  # success | blocking | non_blocking_error | cancelled
