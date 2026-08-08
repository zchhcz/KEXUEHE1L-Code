"""CronCreate / CronDelete / CronList 工具。对应原版 packages/builtin-tools/src/
tools/ScheduleCronTool/{CronCreateTool,CronDeleteTool,CronListTool}.ts。

CronCreate:调度 prompt 在未来时刻触发(recurring 或 one-shot)。
CronDelete:按 id 取消。
CronList:列出所有任务。
"""

from __future__ import annotations

import os

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import CRON_CREATE_TOOL_NAME, CRON_DELETE_TOOL_NAME, CRON_LIST_TOOL_NAME
from ccp.services.cron import (
    add_cron_task,
    cron_to_human,
    list_all_cron_tasks,
    parse_cron_expression,
    remove_cron_tasks,
    set_project_root,
)

DEFAULT_MAX_AGE_DAYS = 7
_MAX_JOBS = 50


def _is_enabled() -> bool:
    """对应原版 isKairosCronEnabled。KEXUEHE1L_DISABLE_CRON 关闭,默认开。"""
    return os.environ.get("KEXUEHE1L_DISABLE_CRON", "").lower() not in ("1", "true", "yes", "on")


def _is_durable_enabled() -> bool:
    """对应原版 isDurableCronEnabled(默认 true)。"""
    return os.environ.get("KEXUEHE1L_DISABLE_DURABLE_CRON", "").lower() not in ("1", "true", "yes", "on")


# ── CronCreate ────────────────────────────────────────────────────────────────
class CronCreateInput(BaseModel):
    cron: str = Field(..., description='Standard 5-field cron expression in local time: "M H DoM Mon DoW" (e.g. "*/5 * * * *" = every 5 minutes, "30 14 28 2 *" = Feb 28 at 2:30pm local once).')
    prompt: str = Field(..., description="The prompt to enqueue at each fire time.")
    recurring: bool | None = Field(True, description=f"true (default) = fire on every cron match until deleted or auto-expired after {DEFAULT_MAX_AGE_DAYS} days. false = fire once at the next match, then auto-delete. Use false for one-shot requests with pinned minute/hour/dom/month.")
    durable: bool | None = Field(False, description="true = persist to .claude/scheduled_tasks.json and survive restarts. false (default) = in-memory only, dies when this Claude session ends.")


def _cron_create_prompt() -> str:
    durable_section = (
        "## Durability\n\n"
        "By default (durable: false) the job lives only in this Claude session - nothing is written to disk, "
        "and the job is gone when Claude exits. Pass durable: true to write to .claude/scheduled_tasks.json so "
        'the job survives restarts. Only use durable: true when the user explicitly asks for the task to persist '
        '("keep doing this every day", "set this up permanently"). Most "remind me in 5 minutes" / "check back in an hour" '
        "requests should stay session-only."
    ) if _is_durable_enabled() else (
        "## Session-only\n\n"
        "Jobs live only in this Claude session - nothing is written to disk, and the job is gone when Claude exits."
    )
    durable_runtime = (
        "Durable jobs persist to .claude/scheduled_tasks.json and survive session restarts - on next launch they "
        "resume automatically. One-shot durable tasks that were missed while the REPL was closed are surfaced for "
        "catch-up. Session-only jobs die with the process. "
    ) if _is_durable_enabled() else ""
    return (
        "Schedule a prompt to be enqueued at a future time. Use for both recurring schedules and one-shot reminders.\n\n"
        'Uses standard 5-field cron in the user\'s local timezone: minute hour day-of-month month day-of-week. '
        '"0 9 * * *" means 9am local - no timezone conversion needed.\n\n'
        "## One-shot tasks (recurring: false)\n\n"
        'For "remind me at X" or "at <time>, do Y" requests - fire once then auto-delete.\n'
        'Pin minute/hour/day-of-month/month to specific values:\n'
        '  "remind me at 2:30pm today to check the deploy" -> cron: "30 14 <today_dom> <today_month> *", recurring: false\n'
        '  "tomorrow morning, run the smoke test" -> cron: "57 8 <tomorrow_dom> <tomorrow_month> *", recurring: false\n\n'
        "## Recurring jobs (recurring: true, the default)\n\n"
        'For "every N minutes" / "every hour" / "weekdays at 9am" requests:\n'
        '  "*/5 * * * *" (every 5 min), "0 * * * *" (hourly), "0 9 * * 1-5" (weekdays at 9am local)\n\n'
        "## Avoid the :00 and :30 minute marks when the task allows it\n\n"
        'Every user who asks for "9am" gets `0 9`, and every user who asks for "hourly" gets `0 *` - which means '
        "requests from across the planet land on the API at the same instant. When the user's request is approximate, "
        'pick a minute that is NOT 0 or 30:\n'
        '  "every morning around 9" -> "57 8 * * *" or "3 9 * * *" (not "0 9 * * *")\n'
        '  "hourly" -> "7 * * * *" (not "0 * * * *")\n'
        '  "in an hour or so, remind me to..." -> pick whatever minute you land on, don\'t round\n\n'
        "Only use minute 0 or 30 when the user names that exact time and clearly means it (\"at 9:00 sharp\", "
        '"at half past", coordinating with a meeting). When in doubt, nudge a few minutes early or late - the user '
        "will not notice, and the fleet will.\n\n"
        f"{durable_section}\n\n"
        "## Runtime behavior\n\n"
        f"Jobs only fire while the REPL is idle (not mid-query). {durable_runtime}"
        "The scheduler adds a small deterministic jitter on top of whatever you pick: recurring tasks fire up to "
        "10% of their period late (max 15 min); one-shot tasks landing on :00 or :30 fire up to 90 s early. Picking an "
        "off-minute is still the bigger lever.\n\n"
        f"Recurring tasks auto-expire after {DEFAULT_MAX_AGE_DAYS} days - they fire one final time, then are deleted. "
        f"This bounds session lifetime. Tell the user about the {DEFAULT_MAX_AGE_DAYS}-day limit when scheduling "
        f"recurring jobs.\n\n"
        f"Returns a job ID you can pass to {CRON_DELETE_TOOL_NAME}."
    )


class CronCreateTool(Tool):
    name = CRON_CREATE_TOOL_NAME
    search_hint = "schedule a recurring or one-shot prompt"
    max_result_size_chars = 100_000
    should_defer = True
    input_schema = CronCreateInput

    def is_enabled(self) -> bool:
        return _is_enabled()

    async def description(self, input_: dict, options: dict) -> str:
        return "Schedule a prompt to run at a future time - recurring on a cron schedule, or once at a specific time."

    async def prompt(self) -> str:
        return _cron_create_prompt()

    def validate_input(self, input_: dict) -> ValidationResult:
        cron = (input_ or {}).get("cron", "")
        fields = parse_cron_expression(cron)
        if fields is None:
            return ValidationResult.fail(f"Invalid cron expression: {cron}", error_code=1)
        if not (input_ or {}).get("prompt"):
            return ValidationResult.fail("prompt is required")
        # 任务数上限
        if len(list_all_cron_tasks()) >= _MAX_JOBS:
            return ValidationResult.fail(f"Maximum of {_MAX_JOBS} scheduled jobs reached")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        cron = args["cron"]
        prompt = args["prompt"]
        recurring = args.get("recurring")
        if recurring is None:
            recurring = True
        durable = args.get("durable")
        if durable is None:
            durable = False
        effective_durable = bool(durable) and _is_durable_enabled()

        # 设项目根(供 durable 文件路径)
        cwd = getattr(context, "cwd", None) or os.getcwd()
        set_project_root(cwd)

        task_id = add_cron_task(cron, prompt, recurring, effective_durable)
        human = cron_to_human(cron)
        where = (
            "Persisted to .claude/scheduled_tasks.json" if effective_durable
            else "Session-only (not written to disk, dies when Claude exits)"
        )
        if recurring:
            msg = (f"Scheduled recurring job {task_id} ({human}). {where}. "
                   f"Auto-expires after {DEFAULT_MAX_AGE_DAYS} days. Use CronDelete to cancel sooner.")
        else:
            msg = f"Scheduled one-shot task {task_id} ({human}). {where}. It will fire once then auto-delete."
        return ToolResult(data=msg)


# ── CronDelete ────────────────────────────────────────────────────────────────
class CronDeleteInput(BaseModel):
    id: str = Field(..., description="Job ID returned by CronCreate.")


class CronDeleteTool(Tool):
    name = CRON_DELETE_TOOL_NAME
    search_hint = "cancel a scheduled cron job"
    max_result_size_chars = 100_000
    should_defer = True
    input_schema = CronDeleteInput

    def is_enabled(self) -> bool:
        return _is_enabled()

    async def description(self, input_: dict, options: dict) -> str:
        return "Cancel a scheduled cron job by ID"

    async def prompt(self) -> str:
        durable = _is_durable_enabled()
        where = ".claude/scheduled_tasks.json (durable jobs) or the in-memory session store (session-only jobs)" if durable \
            else "the in-memory session store"
        return f"Cancel a cron job previously scheduled with {CRON_CREATE_TOOL_NAME}. Removes it from {where}."

    def validate_input(self, input_: dict) -> ValidationResult:
        task_id = (input_ or {}).get("id", "")
        if not task_id:
            return ValidationResult.fail("id is required")
        if not any(t.id == task_id for t in list_all_cron_tasks()):
            return ValidationResult.fail(f"No scheduled job with id '{task_id}'", error_code=1)
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        task_id = args["id"]
        ok = remove_cron_tasks(task_id)
        if ok:
            return ToolResult(data=f"Deleted job {task_id}.")
        return ToolResult(data=f"No scheduled job with id '{task_id}'.")


# ── CronList ──────────────────────────────────────────────────────────────────
class CronListInput(BaseModel):
    pass


class CronListTool(Tool):
    name = CRON_LIST_TOOL_NAME
    search_hint = "list active cron jobs"
    max_result_size_chars = 100_000
    should_defer = True
    input_schema = CronListInput

    def is_enabled(self) -> bool:
        return _is_enabled()

    def is_read_only(self, input_: dict) -> bool:
        return True

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    async def description(self, input_: dict, options: dict) -> str:
        return "List scheduled cron jobs"

    async def prompt(self) -> str:
        durable = _is_durable_enabled()
        where = "both durable (.claude/scheduled_tasks.json) and session-only" if durable else "in this session"
        return f"List all cron jobs scheduled via {CRON_CREATE_TOOL_NAME}, {where}."

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        cwd = getattr(context, "cwd", None) or os.getcwd()
        set_project_root(cwd)
        tasks = list_all_cron_tasks()
        if not tasks:
            return ToolResult(data="No scheduled cron jobs.")
        lines = ["Scheduled cron jobs:", ""]
        for t in tasks:
            human = cron_to_human(t.cron)
            kind = "recurring" if t.recurring else "one-shot"
            dur = "durable" if t.durable else "session"
            lines.append(f"  {t.id}  {human}  [{kind}, {dur}]")
            lines.append(f"    prompt: {t.prompt[:100]}")
        return ToolResult(data="\n".join(lines))
