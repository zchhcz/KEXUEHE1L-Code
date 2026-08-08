"""EnterPlanMode / ExitPlanMode 工具。对应原版 packages/builtin-tools/src/tools/
EnterPlanModeTool/ + ExitPlanModeTool/ExitPlanModeV2Tool.ts。

EnterPlanMode:切到 plan 权限模式(只读探索,写计划文件,不直接改代码)。
ExitPlanMode:计划写完,请求用户审批;审批后恢复 pre_plan_mode 模式开始编码。
plan 文件路径:`~/.claude/projects/<encoded-cwd>/plan-<slug>.md`。
"""

from __future__ import annotations

import os
import uuid

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import ENTER_PLAN_MODE_TOOL_NAME, EXIT_PLAN_MODE_V2_TOOL_NAME

ASK = "AskUserQuestion"
EXIT = EXIT_PLAN_MODE_V2_TOOL_NAME


class EnterPlanModeInput(BaseModel):
    pass


class AllowedPrompt(BaseModel):
    tool: str = Field("Bash", description="The tool this prompt applies to")
    prompt: str = Field(..., description='Semantic description of the action, e.g. "run tests", "install dependencies"')


class ExitPlanModeInput(BaseModel):
    allowedPrompts: list[AllowedPrompt] | None = Field(
        None, description="Prompt-based permissions needed to implement the plan."
    )
    plan: str | None = Field(None, description="The plan content (injected by normalizeToolInput from disk)")
    planFilePath: str | None = Field(None, description="The plan file path (injected by normalizeToolInput)")


_ENTER_PROMPT = (
    "Use this tool proactively when you're about to start a non-trivial implementation task. "
    "Getting user sign-off on your approach before writing code prevents wasted effort and ensures "
    "alignment. This tool transitions you into plan mode where you can explore the codebase and "
    "design an implementation approach for user approval.\n\n"
    "## When to Use This Tool\n\n"
    "**Prefer using EnterPlanMode** for implementation tasks unless they're simple. Use it when ANY "
    "of these conditions apply:\n\n"
    "1. **New Feature Implementation** - Adding meaningful new functionality where the implementation path isn't obvious\n"
    "2. **Multiple Valid Approaches** - The task can be solved in several different ways\n"
    "3. **Code Modifications** - Changes that affect existing behavior or structure, where the user should approve the approach\n"
    "4. **Architectural Decisions** - The task requires choosing between patterns or technologies\n"
    "5. **Multi-File Changes** - The task will likely touch more than 2-3 files\n"
    "6. **Unclear Requirements** - You need to explore before understanding the full scope\n"
    f"7. **User Preferences Matter** - If you would use {ASK} to clarify the approach, use EnterPlanMode instead\n\n"
    "## When NOT to Use This Tool\n\n"
    "Only skip EnterPlanMode for simple tasks:\n"
    "- Single-line or few-line fixes (typos, obvious bugs, small tweaks)\n"
    "- Adding a single function with clear requirements\n"
    "- Tasks where the user has given very specific, detailed instructions\n"
    "- Pure research/exploration tasks (use the Agent tool with explore agent instead)\n\n"
    "## What Happens in Plan Mode\n\n"
    "In plan mode, you'll:\n"
    "1. Thoroughly explore the codebase using Glob, Grep, and Read tools\n"
    "2. Understand existing patterns and architecture\n"
    "3. Design an implementation approach\n"
    f"4. Present your plan to the user for approval\n"
    f"5. Use {ASK} if you need to clarify approaches\n"
    f"6. Exit plan mode with {EXIT} when ready to implement\n\n"
    "## Important Notes\n\n"
    "- This tool REQUIRES user approval - they must consent to entering plan mode\n"
    "- If unsure whether to use it, err on the side of planning - it's better to get alignment upfront than to redo work\n"
    "- Users appreciate being consulted before significant changes are made to their codebase\n"
)

_EXIT_PROMPT = (
    "Use this tool when you are in plan mode and have finished writing your plan to the plan file "
    "and are ready for user approval.\n\n"
    "## How This Tool Works\n"
    "- You should have already written your plan to the plan file specified in the plan mode system message\n"
    "- This tool does NOT take the plan content as a parameter - it will read the plan from the file you wrote\n"
    "- This tool simply signals that you're done planning and ready for the user to review and approve\n"
    "- The user will see the contents of your plan file when they review it\n\n"
    "## When to Use This Tool\n"
    "IMPORTANT: Only use this tool when the task requires planning the implementation steps of a task that requires "
    "writing code. For research tasks where you're gathering information, searching files, reading files or in general "
    "trying to understand the codebase - do NOT use this tool.\n\n"
    "## Before Using This Tool\n"
    "Ensure your plan is complete and unambiguous:\n"
    f"- If you have unresolved questions about requirements or approach, use {ASK} first (in earlier phases)\n"
    "- Once your plan is finalized, use THIS tool to request approval\n\n"
    f"**Important:** Do NOT use {ASK} to ask \"Is this plan okay?\" or \"Should I proceed?\" - that's exactly what "
    "THIS tool does. ExitPlanMode inherently requests user approval of your plan.\n"
)


class EnterPlanModeTool(Tool):
    name = ENTER_PLAN_MODE_TOOL_NAME
    search_hint = "switch to plan mode to design an approach before coding"
    max_result_size_chars = 100_000
    should_defer = True
    input_schema = EnterPlanModeInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Requests permission to enter plan mode for complex tasks requiring exploration and design"

    async def prompt(self) -> str:
        return _ENTER_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return True

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        if getattr(context, "agent_id", None):
            return ToolResult(data="EnterPlanMode tool cannot be used in agent contexts.")

        # 切换权限模式到 plan,记录 pre_plan_mode
        _set_plan_mode(context, "plan")
        msg = (
            "Entered plan mode. You should now focus on exploring the codebase and designing "
            "an implementation approach.\n\n"
            "In plan mode, you should:\n"
            "1. Thoroughly explore the codebase to understand existing patterns\n"
            "2. Identify similar features and architectural approaches\n"
            "3. Consider multiple approaches and their trade-offs\n"
            f"4. Use AskUserQuestion if you need to clarify the approach\n"
            "5. Design a concrete implementation strategy\n"
            f"6. When ready, use ExitPlanMode to present your plan for approval\n\n"
            "Remember: DO NOT write or edit any files yet. This is a read-only exploration and planning phase."
        )
        return ToolResult(data=msg)


class ExitPlanModeTool(Tool):
    name = EXIT_PLAN_MODE_V2_TOOL_NAME
    search_hint = "present plan for approval and start coding (plan mode only)"
    max_result_size_chars = 100_000
    should_defer = True
    input_schema = ExitPlanModeInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Prompts the user to exit plan mode and start coding"

    async def prompt(self) -> str:
        return _EXIT_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return False  # 写计划文件

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    def requires_user_interaction(self) -> bool:
        return True

    def validate_input(self, input_: dict) -> ValidationResult:
        # 非 plan 模式调用直接拒绝(对应原版 validateInput)
        mode = _get_mode(None)
        if mode is not None and mode != "plan":
            return ValidationResult.fail(
                "You are not in plan mode. This tool is only for exiting plan mode after writing a plan. "
                "If your plan was already approved, continue with implementation.",
                error_code=1,
            )
        return ValidationResult.ok()

    def check_permissions(self, input_: dict, context: ToolUseContext):
        from ccp.permissions import PermissionResultAsk

        return PermissionResultAsk(message="Exit plan mode?")

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        is_agent = bool(getattr(context, "agent_id", None))
        plan = args.get("plan")
        file_path = args.get("planFilePath") or _plan_file_path(context)

        # 从磁盘读计划(若未直接传入)
        if plan is None and file_path and os.path.exists(file_path):
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    plan = f.read()
            except Exception:
                plan = None

        # 若 CCR/回调传入了编辑后的计划,同步落盘
        if plan is not None and file_path:
            try:
                os.makedirs(os.path.dirname(file_path), exist_ok=True)
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write(plan)
            except Exception:
                pass

        plan_was_edited = args.get("plan") is not None

        # 恢复 pre_plan_mode
        _restore_mode(context)

        if is_agent:
            return ToolResult(
                data='User has approved the plan. There is nothing else needed from you now. Please respond with "ok"'
            )
        if not plan or not plan.strip():
            return ToolResult(data="User has approved exiting plan mode. You can now proceed.")

        label = "Approved Plan (edited by user)" if plan_was_edited else "Approved Plan"
        return ToolResult(
            data=(
                "User has approved your plan. You can now start coding. "
                "Start with updating your todo list if applicable\n\n"
                f"Your plan has been saved to: {file_path}\n"
                "You can refer back to it if needed during implementation.\n\n"
                f"## {label}:\n{plan}"
            )
        )


# ============================================================================
# 权限模式切换辅助(对应原版 handlePlanModeTransition / setHasExitedPlanMode)
# ============================================================================
def _get_app_state(context: ToolUseContext):
    if context is None or context.get_app_state is None:
        return None
    try:
        return context.get_app_state()
    except Exception:
        return None


def _get_mode(context: ToolUseContext | None):
    st = _get_app_state(context) if context is not None else None
    if st is None:
        return None
    tpc = getattr(st, "tool_permission_context", None) or (st.get("tool_permission_context") if isinstance(st, dict) else None)
    if tpc is None:
        return None
    return getattr(tpc, "mode", None) or (tpc.get("mode") if isinstance(tpc, dict) else None)


def _set_plan_mode(context: ToolUseContext, mode: str) -> None:
    """设置权限模式(供 EnterPlanMode/ExitPlanMode 用)。"""
    if context.set_app_state is None or context.get_app_state is None:
        return

    def _update(prev):
        tpc = getattr(prev, "tool_permission_context", None)
        if tpc is None and isinstance(prev, dict):
            tpc = prev.get("tool_permission_context")
        if tpc is None:
            return prev
        # 记录 pre_plan_mode
        if mode == "plan":
            cur_mode = getattr(tpc, "mode", None) or (tpc.get("mode") if isinstance(tpc, dict) else None)
            if hasattr(tpc, "pre_plan_mode"):
                tpc.pre_plan_mode = cur_mode
            elif isinstance(tpc, dict):
                tpc["pre_plan_mode"] = cur_mode
        if hasattr(tpc, "mode"):
            tpc.mode = mode
        elif isinstance(tpc, dict):
            tpc["mode"] = mode
        return prev

    context.set_app_state(_update)


def _restore_mode(context: ToolUseContext) -> None:
    """退出 plan 模式,恢复 pre_plan_mode(默认 default)。"""
    if context.set_app_state is None or context.get_app_state is None:
        return

    def _update(prev):
        tpc = getattr(prev, "tool_permission_context", None)
        if tpc is None and isinstance(prev, dict):
            tpc = prev.get("tool_permission_context")
        if tpc is None:
            return prev
        restore = getattr(tpc, "pre_plan_mode", None)
        if restore is None and isinstance(tpc, dict):
            restore = tpc.get("pre_plan_mode")
        restore = restore or "default"
        if hasattr(tpc, "mode"):
            tpc.mode = restore
            tpc.pre_plan_mode = None
        elif isinstance(tpc, dict):
            tpc["mode"] = restore
            tpc["pre_plan_mode"] = None
        return prev

    context.set_app_state(_update)


def _plan_file_path(context: ToolUseContext) -> str:
    """计划文件路径。对应原版 getPlanFilePath。"""
    cwd = getattr(context, "cwd", None) or os.getcwd()
    encoded = cwd.replace(os.sep, "-").replace(":", "-").lstrip("-")
    home = os.path.expanduser("~")
    plans_dir = os.path.join(home, ".claude", "projects", encoded)
    slug = uuid.uuid4().hex[:8]
    return os.path.join(plans_dir, f"plan-{slug}.md")
