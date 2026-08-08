"""TodoWrite 工具。对应原版 packages/builtin-tools/src/tools/TodoWriteTool/。

管理任务待办列表,状态 pending/in_progress/completed。存到 app state 渲染给用户。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import TODO_WRITE_TOOL_NAME


class TodoItem(BaseModel):
    content: str = Field(..., description="The task description.")
    status: str = Field("pending", description="pending | in_progress | completed")
    activeForm: str | None = Field(None, description="Present-tense label shown while in progress.")


class TodoWriteInput(BaseModel):
    todos: list[TodoItem] = Field(..., description="The full updated todo list (replaces the previous list).")


_TODO_PROMPT = """\
Use this tool to create and manage a task list for the current session.

Usage:
- This tool replaces the previous todo list with the new one you provide.
- Keep exactly one todo as `in_progress` at a time; mark it `completed` as soon as it's done.
- Use it to plan multi-step work and help the user track progress.
- Each todo has `content`, `status` (pending|in_progress|completed), and optional `activeForm`.
"""


class TodoWriteTool(Tool):
    name = TODO_WRITE_TOOL_NAME
    input_schema = TodoWriteInput
    max_result_size_chars = 2000

    async def description(self, input_: dict, options: dict) -> str:
        todos = (input_ or {}).get("todos", [])
        n = len(todos)
        return f"Update todo list ({n} items)"

    async def prompt(self) -> str:
        return _TODO_PROMPT

    def is_read_only(self, input_: dict) -> bool:
        return False

    def validate_input(self, input_: dict) -> ValidationResult:
        todos = (input_ or {}).get("todos")
        if not isinstance(todos, list):
            return ValidationResult.fail("todos must be a list")
        in_progress = sum(1 for t in todos if t.get("status") == "in_progress")
        if in_progress > 1:
            return ValidationResult.fail("Only one todo can be in_progress at a time")
        for t in todos:
            if t.get("status") not in ("pending", "in_progress", "completed"):
                return ValidationResult.fail(f"invalid status: {t.get('status')}")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        todos = args.get("todos", [])
        # 写入 app state(供 UI 渲染)
        if context.set_app_state is not None and context.get_app_state is not None:
            def _update(prev):
                # prev 可能是 AppState 对象或 dict
                if hasattr(prev, "todos"):
                    prev.todos = todos
                elif isinstance(prev, dict):
                    prev["todos"] = todos
                return prev
            context.set_app_state(_update)
        elif context.get_app_state is not None:
            prev = context.get_app_state()
            if hasattr(prev, "todos"):
                prev.todos = todos
            elif isinstance(prev, dict):
                prev["todos"] = todos

        n = len(todos)
        done = sum(1 for t in todos if t.get("status") == "completed")
        return ToolResult(data=f"Todos updated ({done}/{n} completed).")
