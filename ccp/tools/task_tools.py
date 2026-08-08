"""Task* 工具(v2)。对应原版 packages/builtin-tools/src/tools/Task{Create,Update,
List,Get,Output,Stop}Tool/。

结构化任务列表(subject/description/status/owner/blockedBy/blocks)+ 后台任务
输出/停止。与 P1 的 TodoWrite(简化版)共存:Task* 是更结构化的 v2。
"""

from __future__ import annotations

import asyncio

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import (
    TASK_CREATE_TOOL_NAME,
    TASK_GET_TOOL_NAME,
    TASK_LIST_TOOL_NAME,
    TASK_OUTPUT_TOOL_NAME,
    TASK_STOP_TOOL_NAME,
    TASK_UPDATE_TOOL_NAME,
)
from ccp.services.tasks import (
    create_task,
    get_background_task,
    get_task,
    list_tasks,
    register_background_task,
    stop_background_task,
    update_task,
)

MAX_RESULT_SIZE_TASK = 100_000
TASK_STATUSES = ("pending", "in_progress", "completed", "blocked")


# ── TaskCreate ────────────────────────────────────────────────────────────────
class TaskCreateInput(BaseModel):
    subject: str = Field(..., description="A brief title for the task")
    description: str = Field(..., description="What needs to be done")
    activeForm: str | None = Field(None, description="Present-tense label shown while the task is in progress")
    metadata: dict | None = Field(None, description="Optional metadata for the task")


class TaskCreateTool(Tool):
    name = TASK_CREATE_TOOL_NAME
    search_hint = "create a task in the task list"
    max_result_size_chars = MAX_RESULT_SIZE_TASK
    should_defer = True
    input_schema = TaskCreateInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Create a new task in the task list"

    async def prompt(self) -> str:
        return (
            "Use this tool to create a structured task list for your current coding session. This helps you track "
            "progress, organize complex tasks, and demonstrate thoroughness to the user.\n\n"
            "## When to Use This Tool\n\n"
            "- Complex multi-step tasks (3+ distinct steps)\n"
            "- Non-trivial and complex tasks requiring careful planning\n"
            "- Plan mode - create a task list to track the work\n"
            "- User explicitly requests a todo list\n"
            "- User provides multiple tasks (numbered or comma-separated)\n\n"
            "## When NOT to Use This Tool\n\n"
            "- Only a single, straightforward task\n"
            "- The task is trivial and tracking provides no organizational benefit\n"
            "- The task can be completed in less than 3 trivial steps\n"
            "- The task is purely conversational or informational\n\n"
            "## Task Fields\n\n"
            "- **subject**: A brief, actionable title in imperative form (e.g., \"Fix authentication bug in login flow\")\n"
            "- **description**: What needs to be done (include enough detail for completion)\n"
            "- **activeForm** (optional): Present-tense label shown while in progress\n"
        )

    def is_concurrency_safe(self, input_: dict) -> bool:
        return False

    async def call(self, args, context, can_use_tool=None, parent_message=None, on_progress=None) -> ToolResult:
        task = create_task(
            args["subject"], args["description"],
            active_form=args.get("activeForm"), metadata=args.get("metadata"),
        )
        return ToolResult(data=f"Created task #{task.id}: {task.subject} (status: pending)")


# ── TaskUpdate ────────────────────────────────────────────────────────────────
class TaskUpdateInput(BaseModel):
    taskId: str = Field(..., description="The ID of the task to update")
    subject: str | None = Field(None, description="New subject for the task")
    description: str | None = Field(None, description="New description for the task")
    status: str | None = Field(None, description="New status for the task (pending|in_progress|completed|blocked|deleted)")
    activeForm: str | None = Field(None, description="New active form label")
    owner: str | None = Field(None, description="New owner for the task")
    blockedBy: list[str] | None = Field(None, description="Task IDs this task is blocked by")
    blocks: list[str] | None = Field(None, description="Task IDs this task blocks")
    metadata: dict | None = Field(None, description="Metadata to merge into the task")


class TaskUpdateTool(Tool):
    name = TASK_UPDATE_TOOL_NAME
    search_hint = "update a task"
    max_result_size_chars = MAX_RESULT_SIZE_TASK
    should_defer = True
    input_schema = TaskUpdateInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Update an existing task"

    async def prompt(self) -> str:
        return (
            "Update an existing task. Use status changes to track progress:\n"
            "- Mark `in_progress` BEFORE beginning work on a task\n"
            "- Mark `completed` when done\n"
            "- Mark `blocked` if blocked, with `blockedBy` listing the blocking task IDs\n"
            "- Use `deleted` status to remove a task (logical delete)\n\n"
            "Only one task should be `in_progress` at a time. Pass only the fields you want to change.\n"
        )

    def is_concurrency_safe(self, input_: dict) -> bool:
        return False

    def validate_input(self, input_: dict) -> ValidationResult:
        status = (input_ or {}).get("status")
        if status is not None and status not in (*TASK_STATUSES, "deleted"):
            return ValidationResult.fail(f"invalid status: {status}")
        return ValidationResult.ok()

    async def call(self, args, context, can_use_tool=None, parent_message=None, on_progress=None) -> ToolResult:
        task_id = args["taskId"]
        task, updated = update_task(task_id, **{k: v for k, v in args.items() if k != "taskId"})
        if task is None and "deleted" not in (updated or []):
            return ToolResult(data=f"Task {task_id} not found.")
        if "status" in updated and updated and args.get("status") == "deleted":
            return ToolResult(data=f"Deleted task #{task_id}.")
        return ToolResult(data=f"Updated task #{task_id} ({', '.join(updated) or 'no changes'}).")


# ── TaskList ───────────────────────────────────────────────────────────────────
class TaskListInput(BaseModel):
    pass


class TaskListTool(Tool):
    name = TASK_LIST_TOOL_NAME
    search_hint = "list all tasks"
    max_result_size_chars = MAX_RESULT_SIZE_TASK
    should_defer = True
    input_schema = TaskListInput

    async def description(self, input_: dict, options: dict) -> str:
        return "List all tasks"

    async def prompt(self) -> str:
        return "List all tasks in the current session's task list, with their status, owner, and blocking relationships."

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    def is_read_only(self, input_: dict) -> bool:
        return True

    async def call(self, args, context, can_use_tool=None, parent_message=None, on_progress=None) -> ToolResult:
        tasks = list_tasks()
        if not tasks:
            return ToolResult(data="No tasks.")
        lines = ["Tasks:", ""]
        for t in tasks:
            owner = f" ({t.owner})" if t.owner else ""
            blocked = f" blocked by {','.join(t.blocked_by)}" if t.blocked_by else ""
            lines.append(f"  #{t.id} [{t.status}] {t.subject}{owner}{blocked}")
        return ToolResult(data="\n".join(lines))


# ── TaskGet ───────────────────────────────────────────────────────────────────
class TaskGetInput(BaseModel):
    taskId: str = Field(..., description="The ID of the task to retrieve")


class TaskGetTool(Tool):
    name = TASK_GET_TOOL_NAME
    search_hint = "retrieve a task by ID"
    max_result_size_chars = MAX_RESULT_SIZE_TASK
    should_defer = True
    input_schema = TaskGetInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Retrieve a task by ID"

    async def prompt(self) -> str:
        return "Retrieve a single task by its ID, including full description and dependency relationships."

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    def is_read_only(self, input_: dict) -> bool:
        return True

    async def call(self, args, context, can_use_tool=None, parent_message=None, on_progress=None) -> ToolResult:
        task = get_task(args["taskId"])
        if task is None:
            return ToolResult(data=f"Task {args['taskId']} not found.")
        lines = [
            f"Task #{task.id}: {task.subject}",
            f"Status: {task.status}",
            f"Description: {task.description}",
        ]
        if task.owner:
            lines.append(f"Owner: {task.owner}")
        if task.active_form:
            lines.append(f"Active form: {task.active_form}")
        if task.blocked_by:
            lines.append(f"Blocked by: {', '.join(task.blocked_by)}")
        if task.blocks:
            lines.append(f"Blocks: {', '.join(task.blocks)}")
        return ToolResult(data="\n".join(lines))


# ── TaskOutput ────────────────────────────────────────────────────────────────
class TaskOutputInput(BaseModel):
    task_id: str = Field(..., description="The task ID to get output from")
    block: bool = Field(True, description="Whether to wait for completion")
    timeout: int = Field(30_000, description="Max wait time in ms (max 600000)")


class TaskOutputTool(Tool):
    name = TASK_OUTPUT_TOOL_NAME
    search_hint = "retrieve output from a running background task"
    max_result_size_chars = MAX_RESULT_SIZE_TASK
    input_schema = TaskOutputInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Retrieve output from a running background task"

    async def prompt(self) -> str:
        return (
            "Retrieve output from a running background task (agent or shell). Use block=true (default) to wait for "
            "completion, or block=false for a non-blocking check. Use TaskStop to terminate a running task."
        )

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    def is_read_only(self, input_: dict) -> bool:
        return True

    def validate_input(self, input_: dict) -> ValidationResult:
        timeout = (input_ or {}).get("timeout", 30000)
        if timeout < 0 or timeout > 600_000:
            return ValidationResult.fail("timeout must be between 0 and 600000")
        return ValidationResult.ok()

    async def call(self, args, context, can_use_tool=None, parent_message=None, on_progress=None) -> ToolResult:
        task_id = args["task_id"]
        block = args.get("block", True)
        timeout_ms = args.get("timeout", 30_000)
        bt = get_background_task(task_id)
        if bt is None:
            return ToolResult(data=f"Task {task_id} not found. (it may have completed and been cleaned up)")

        if block and bt.status == "running":
            waited = 0
            step = 0.2
            while bt.status == "running" and waited < timeout_ms / 1000:
                await asyncio.sleep(step)
                waited += step
        status = bt.status
        output = "".join(bt.output) if bt.output else ""
        if status == "running":
            retrieval = "not_ready"
            msg = f"Task {task_id} still running (status: running). Partial output:\n{output}"
        else:
            retrieval = "success"
            result = bt.result or ""
            msg = f"Task {task_id} finished (status: {status}).\nOutput:\n{output}\n{result}".strip()
        return ToolResult(data=f"[retrieval: {retrieval}]\n{msg}")


# ── TaskStop ──────────────────────────────────────────────────────────────────
class TaskStopInput(BaseModel):
    task_id: str = Field(..., description="The ID of the task to stop")
    shell_id: str | None = Field(None, description="Deprecated: use task_id instead")


class TaskStopTool(Tool):
    name = TASK_STOP_TOOL_NAME
    search_hint = "kill a running background task"
    max_result_size_chars = MAX_RESULT_SIZE_TASK
    input_schema = TaskStopInput

    async def description(self, input_: dict, options: dict) -> str:
        return "Stop a running background task by its ID"

    async def prompt(self) -> str:
        return (
            "- Stops a running background task by its ID\n"
            "- Takes a task_id parameter identifying the task to stop\n"
            "- Returns a success or failure status\n"
            "- Use this tool when you need to terminate a long-running task\n"
        )

    def is_concurrency_safe(self, input_: dict) -> bool:
        return False

    def validate_input(self, input_: dict) -> ValidationResult:
        tid = (input_ or {}).get("task_id") or (input_ or {}).get("shell_id")
        if not tid:
            return ValidationResult.fail("Missing required parameter: task_id")
        return ValidationResult.ok()

    async def call(self, args, context, can_use_tool=None, parent_message=None, on_progress=None) -> ToolResult:
        task_id = args.get("task_id") or args.get("shell_id")
        bt = get_background_task(task_id)
        if bt is None:
            return ToolResult(data=f"Task {task_id} not found.")
        ok, message = stop_background_task(task_id)
        return ToolResult(data=message if ok else message)
