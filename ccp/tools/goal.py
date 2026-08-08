"""GoalTool。对应原版 packages/builtin-tools/src/tools/GoalTool/。

模型经此工具标记目标 complete(经 Completion Audit)或 blocked(3 连击规则)。
action=get 返回当前 goal 快照;action=update 转换到终态。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from ccp.Tool import Tool, ToolResult, ToolUseContext, ValidationResult
from ccp.constants.tools import GOAL_TOOL_NAME
from ccp.services.goal import (
    complete_goal,
    get_goal,
    persist_current_goal,
    record_blocked_attempt,
)
from ccp.services.goal.prompts import build_goal_context_block
from ccp.services.goal.state import format_goal_elapsed, format_goal_status, get_active_elapsed_s


class GoalToolInput(BaseModel):
    action: str = Field("get", description="'get' returns current goal state. 'update' transitions to a terminal status (requires status).")
    status: str | None = Field(None, description="For update: 'complete' or 'blocked'.")
    reason: str | None = Field(None, description="For update: summary (complete) or the specific blocker (blocked).")


_GOAL_TOOL_PROMPT = """\
Use this tool to interact with the active thread goal.

## Actions
### get
Returns the current goal state (objective, status, token usage, elapsed time, turns executed).
No input required beyond `action: "get"`.

### update
Transition the goal to a terminal status. Only two values are accepted:
- **complete** - All requirements are verified (see Completion Audit below).
- **blocked** - An insurmountable obstacle has persisted for 3+ consecutive turns (see Blocked Audit below).

When marking complete, provide a brief `reason` summarising what was achieved.
When marking blocked, provide a `reason` describing the specific blocker.

## Completion Audit (required before marking complete)
1. Derive concrete requirements from the objective.
2. Preserve the original scope - do not redefine success around existing work.
3. For every requirement, identify authoritative evidence (test output, file content, command result).
4. Treat tests and manifests as evidence only after confirming they cover the requirement.
5. Treat uncertain or indirect evidence as "not achieved".
6. The audit must PROVE completion, not merely fail to find remaining work.

## Blocked Audit (required before marking blocked)
1. The same blocking condition must persist across at least 3 consecutive continuation turns.
2. "Difficult", "slow", or "partially incomplete" is NOT blocked.
3. Only genuinely insurmountable obstacles qualify (missing credentials, external service down, etc.).

## Important
- You cannot pause, resume, or clear a goal - only the user can do that via `/goal`.
- If no goal is active, `get` returns a message saying so; `update` returns an error.
- On completion, the tool result includes a usage report (tokens, time, turns).
"""


class GoalTool(Tool):
    name = GOAL_TOOL_NAME
    input_schema = GoalToolInput
    max_result_size_chars = 50_000
    should_defer = True

    async def description(self, input_: dict, options: dict) -> str:
        return "Interact with the active thread goal (get state, or mark complete/blocked)"

    async def prompt(self) -> str:
        return _GOAL_TOOL_PROMPT

    def is_enabled(self) -> bool:
        import os

        return os.environ.get("CCP_DISABLE_GOAL", "").lower() not in ("1", "true", "yes")

    def is_read_only(self, input_: dict) -> bool:
        return (input_ or {}).get("action", "get") == "get"

    def is_concurrency_safe(self, input_: dict) -> bool:
        return True

    def validate_input(self, input_: dict) -> ValidationResult:
        input_ = input_ or {}
        action = input_.get("action", "get")
        if action not in ("get", "update"):
            return ValidationResult.fail(f"action must be 'get' or 'update', got '{action}'")
        if action == "update":
            status = input_.get("status")
            if status not in ("complete", "blocked"):
                return ValidationResult.fail("update requires status 'complete' or 'blocked'")
        return ValidationResult.ok()

    async def call(
        self,
        args: dict,
        context: ToolUseContext,
        can_use_tool=None,
        parent_message=None,
        on_progress=None,
    ) -> ToolResult:
        args = args or {}
        action = args.get("action", "get")
        session_id = getattr(context, "session_id", None)
        transcript_path = getattr(context, "transcript_path", None)
        g = get_goal(session_id)

        if action == "get":
            if g is None:
                return ToolResult(data="No active goal. The user can set one with `/goal <objective>`.")
            return ToolResult(data=_snapshot(g))

        # update
        if g is None:
            return ToolResult(data="Error: no active goal to update.")
        status = args.get("status")
        reason = args.get("reason")
        if status == "complete":
            report = _completion_report(g, reason)
            complete_goal(session_id)
            persist_current_goal(session_id, transcript_path)
            return ToolResult(data=f"Goal marked complete.\n{report}")
        # blocked
        r = reason or "unspecified blocker"
        result = record_blocked_attempt(r, session_id)
        if result is None:
            return ToolResult(data="Error: no active goal to update.")
        persist_current_goal(session_id, transcript_path)
        if result["status"] == "blocked":
            return ToolResult(
                data=f"Goal marked as blocked after {result['attempts']} consecutive attempts. Reason: {r}"
            )
        return ToolResult(
            data=f"Blocked attempt {result['attempts']} recorded. The goal remains active - the same "
                 f"condition must persist for 3 consecutive turns before it is marked blocked."
        )


def _snapshot(g) -> str:
    return (
        f"{format_goal_status(g)}\n\n"
        f"{build_goal_context_block(g)}"
    )


def _completion_report(g, reason: str | None) -> str:
    elapsed = format_goal_elapsed(get_active_elapsed_s(g))
    budget = f" / {g.token_budget}" if g.token_budget is not None else ""
    lines = [
        "Goal achieved - usage report:",
        f"  Token usage: {g.tokens_used}{budget}",
        f"  Active time: {elapsed}",
        f"  Continuation turns: {g.turns_executed}",
    ]
    if reason:
        lines.append(f"  Summary: {reason}")
    return "\n".join(lines)
