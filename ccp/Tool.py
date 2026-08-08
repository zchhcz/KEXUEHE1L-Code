"""Tool 类型与工具调用上下文。严格对应原版 src/Tool.ts。

原版 Tool 是结构化类型(35+ 字段),任何满足该形状的对象即工具。
Python 端用基类 Tool + 可覆盖方法表达,默认值对应原版 buildTool 的兜底:
  isEnabled -> True, isReadOnly -> False, isDestructive -> False,
  checkPermissions -> { behavior: 'allow', updatedInput }。
Zod schema 用 pydantic BaseModel 表达(一一对应)。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, runtime_checkable

from pydantic import BaseModel

from ccp.permissions import (
    PermissionResult,
    PermissionResultAllow,
    ToolPermissionContext,
)
from ccp.session.messages import Message, Usage


# ============================================================================
# 输入校验结果  (对应原版 ValidationResult)
# ============================================================================
@dataclass
class ValidationResult:
    result: bool
    message: str | None = None
    error_code: int | None = None

    @staticmethod
    def ok() -> "ValidationResult":
        return ValidationResult(result=True)

    @staticmethod
    def fail(message: str, error_code: int = 400) -> "ValidationResult":
        return ValidationResult(result=False, message=message, error_code=error_code)


# ============================================================================
# 工具执行结果  (对应原版 ToolResult<T>)
# ============================================================================
@dataclass
class ToolResult:
    data: Any = None
    new_messages: list[Message] = field(default_factory=list)
    # 仅对非并发安全工具生效:可改写上下文
    context_modifier: Callable[["ToolUseContext"], "ToolUseContext"] | None = None
    # MCP 透传元数据
    mcp_meta: dict | None = None


# ============================================================================
# 进度回调  (对应原版 ToolCallProgress)
# ============================================================================
@dataclass
class ToolProgress:
    tool_use_id: str
    data: Any


ToolCallProgress = Callable[[ToolProgress], None]
CanUseToolFn = Callable[..., Any]  # 权限 UI 回调,签名与原版 useCanUseTool 对齐


# ============================================================================
# 工具使用上下文  (对应原版 ToolUseContext)
# ============================================================================
@dataclass
class ToolUseContext:
    """工具调用时贯穿的上下文。

    对应原版 ToolUseContext.options 字段平铺到此处:
      mainLoopModel / tools / thinkingConfig / mcpClients / isNonInteractiveSession / agentDefinitions / maxBudgetUsd
    加上 abortController / readFileState / getAppState / setAppState / messages。
    """

    # options
    commands: list = field(default_factory=list)
    debug: bool = False
    main_loop_model: str = "claude-sonnet-5"
    tools: tuple = ()  # readonly Tool[]
    verbose: bool = False
    thinking_config: Any = None
    mcp_clients: list = field(default_factory=list)
    mcp_resources: dict = field(default_factory=dict)
    is_non_interactive_session: bool = False
    agent_definitions: Any = None
    max_budget_usd: float | None = None
    custom_system_prompt: str | None = None
    append_system_prompt: str | None = None
    query_source: str | None = None
    # API 客户端配置(供 WebFetch 等需调小模型的工具复用主循环凭证)
    client_config: Any = None

    # 运行时
    abort_controller: Any = None  # ccp.utils.abort.AbortController
    read_file_state: Any = None  # FileStateCache
    get_app_state: Callable[[], Any] | None = None
    set_app_state: Callable[[Callable[[Any], Any]], Any] | None = None
    set_tool_jsx: Callable[..., Any] | None = None
    add_notification: Callable[[Any], Any] | None = None
    append_system_message: Callable[[Message], Any] | None = None
    set_in_progress_tool_use_ids: Callable[..., Any] | None = None
    set_response_length: Callable[[Callable[[int], int]], Any] | None = None
    on_compact_progress: Callable[[Any], Any] | None = None

    # 工具自身记录
    messages: list[Message] = field(default_factory=list)
    # 子 agent 标识
    agent_id: str | None = None
    agent_type: str | None = None
    require_can_use_tool: bool = False
    # 权限模式(运行时可覆盖)
    tool_permission_context: ToolPermissionContext = field(
        default_factory=ToolPermissionContext
    )
    # 文件读取限制
    file_reading_limits: dict = field(default_factory=dict)
    glob_limits: dict = field(default_factory=dict)
    # 工具决策记录(防重复弹窗)
    tool_decisions: dict = field(default_factory=dict)
    query_tracking: dict | None = None
    tool_use_id: str | None = None
    # denial tracking(对应原版 localDenialTracking;None 时由 engine 级状态兜底)
    local_denial_tracking: Any = None
    # 子 agent runner(由 QueryEngine.spawn_subagent 注入,供 Task/Workflow/Skill 等工具复用)
    agent_runner: Any = None
    # 会话标识 + transcript 路径(供 Goal/Cron 等持久化用)
    session_id: str | None = None
    transcript_path: str | None = None
    # cwd
    cwd: str | None = None
    # L5 修复:补齐原版 ToolUseContext 缺失的回调入口(默认 None,按 feature 进度逐步注入)。
    # 这些字段为可选项,现有代码不引用它们即保持向后兼容。
    # 刷新工具列表(运行时工具集变化,如 MCP 连接后)
    refresh_tools: Callable[[], Any] | None = None
    # 处理工具的 elicitation(向用户追问额外输入)
    handle_elicitation: Callable[..., Any] | None = None
    # 文件历史状态更新(undo/redo 链路;Edit/Write 后回写)
    update_file_history_state: Callable[..., Any] | None = None
    # 三层压缩 content replacement 状态(MicroCompact/SessionMemoryCompact 用)
    content_replacement_state: Any = None
    # 后台任务 AppState 写入(Task v2 后台 agent/shell 注册)
    set_app_state_for_tasks: Callable[..., Any] | None = None


# ============================================================================
# Tool 基类  (对应原版 Tool<Input, Output, Progress> + buildTool 默认值)
# ============================================================================
class Tool:
    """工具基类。子类实现 call() / description() / input_schema。

    默认实现对应原版 buildTool:
      isEnabled -> True, isReadOnly -> False, isDestructive -> False,
      isConcurrencySafe -> False, checkPermissions -> allow,
      validateInput -> ok, maxResultSizeChars -> 30000。
    """

    # 身份
    name: str = ""
    aliases: list[str] = []
    search_hint: str | None = None

    # 参数 schema(子类覆盖为 pydantic BaseModel 子类)
    input_schema: type[BaseModel] = BaseModel
    # MCP 工具可直接给 JSON schema(否则从 input_schema 推导)
    input_json_schema: dict | None = None

    # 输出上限字符数;超出则持久化到磁盘只回 preview+路径(对应原版 applyToolResultBudget)
    # Read 设为很大(永不持久化,避免 Read->file->Read 循环)
    max_result_size_chars: int = 30000
    strict: bool = False

    # MCP / LSP 标记
    is_mcp: bool = False
    is_lsp: bool = False
    should_defer: bool = False
    always_load: bool = False
    mcp_info: dict | None = None

    # ── 子类必须实现 ───────────────────────────────────────────
    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool: CanUseToolFn | None = None,
        parent_message: Message | None = None,
        on_progress: ToolCallProgress | None = None,
    ) -> ToolResult:
        raise NotImplementedError

    async def description(self, input_: dict, options: dict) -> str:
        """返回给模型看的工具描述(可随输入变化)。"""
        raise NotImplementedError

    # 发给模型的工具说明 prompt(静态部分)
    async def prompt(self) -> str:
        return ""

    # ── 默认实现(可覆盖)─────────────────────────────────────
    def is_enabled(self) -> bool:
        return True

    def is_read_only(self, input_: dict) -> bool:
        return False

    def is_destructive(self, input_: dict) -> bool:
        return False

    def is_concurrency_safe(self, input_: dict) -> bool:
        return False

    def interrupt_behavior(self) -> str:
        return "block"  # 'cancel' | 'block'

    def is_search_or_read_command(self, input_: dict) -> dict:
        return {"isSearch": False, "isRead": False, "isList": False}

    def is_open_world(self, input_: dict) -> bool:
        return False

    def requires_user_interaction(self) -> bool:
        return False

    def inputs_equivalent(self, a: dict, b: dict) -> bool:
        return a == b

    def backfill_observable_input(self, input_: dict) -> None:
        """在 input 副本上补遗留/派生字段,幂等。对应原版 backfillObservableInput。"""
        return None

    def validate_input(self, input_: dict) -> ValidationResult:
        return ValidationResult.ok()

    def check_permissions(
        self, input_: dict, context: ToolUseContext
    ) -> PermissionResult:
        # 默认放行,交由通用权限系统裁决(对应原版 buildTool 默认)
        return PermissionResultAllow(updated_input=None)

    # ── UI 渲染(REPL 端覆盖,这里给默认文本)────────────────
    def render_tool_result_message(self, input_: dict, result: ToolResult) -> str:
        return str(result.data) if result.data is not None else ""

    def render_tool_result_message_for_transcript(
        self, input_: dict, result: ToolResult
    ) -> str:
        return self.render_tool_result_message(input_, result)

    # ── schema 工具方法 ────────────────────────────────────
    def json_schema(self) -> dict:
        """生成发给 API 的 input_schema(JSON schema)。"""
        if self.input_json_schema is not None:
            return self.input_json_schema
        schema = self.input_schema.model_json_schema()
        # API 要求 type: object
        schema.setdefault("type", "object")
        return schema

    def validate_args(self, raw: dict) -> tuple[dict | None, ValidationResult]:
        """用 pydantic 校验输入,返回 (validated_dict, result)。对应原版 validateInput + z.parse。"""
        try:
            model = self.input_schema.model_validate(raw)
            return model.model_dump(exclude_none=False), ValidationResult.ok()
        except Exception as e:  # pydantic.ValidationError
            return None, ValidationResult.fail(
                f"Invalid input for tool {self.name}: {e}", error_code=400
            )


# ============================================================================
# 查找工具  (对应原版 toolMatchesName / findToolByName)
# ============================================================================
def tool_matches_name(tool: Tool, name: str) -> bool:
    return tool.name == name or name in (tool.aliases or [])


def find_tool_by_name(tools: "Tools", name: str) -> Tool | None:
    for t in tools:
        if tool_matches_name(t, name):
            return t
    return None


# Tools 是 Tool 的只读列表
Tools = tuple[Tool, ...]


@runtime_checkable
class ToolLike(Protocol):
    name: str

    async def call(self, *args, **kwargs) -> ToolResult: ...
