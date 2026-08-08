"""Goal 提示词。对应原版 src/services/goal/prompts.ts。

四模板,均包 <goal-steering> XML。continuation 每轮注入;budget_limit 预算耗尽注入一次;
objective_updated 目标更新注入;context_block 系统提示压缩快照。
"""

from __future__ import annotations

from ccp.services.goal.state import GoalState, format_goal_elapsed, get_active_elapsed_s


def build_continuation_prompt(g: GoalState) -> str:
    elapsed = format_goal_elapsed(get_active_elapsed_s(g))
    if g.token_budget is not None:
        remaining = max(0, g.token_budget - g.tokens_used)
        tokens_line = f"- Tokens used: {g.tokens_used} / {g.token_budget} ({remaining} remaining)"
    else:
        tokens_line = f"- Tokens used: {g.tokens_used}"
    return (
        "<goal-steering type=\"continuation\">\n"
        "You have an active goal to work on. Continue making progress.\n\n"
        "## Active Goal\n"
        f"{g.objective}\n\n"
        "## Status\n"
        f"- Elapsed active time: {elapsed}\n"
        f"{tokens_line}\n"
        f"- Continuation turns executed: {g.turns_executed}\n\n"
        "## Instructions\n\n"
        "Continue working towards the goal. Do NOT narrow the scope of the goal - even if you "
        "cannot complete everything in one turn, maintain the full objective and make as much "
        "progress as possible.\n\n"
        "When you believe the goal is fully achieved, use the GoalTool to mark it complete. "
        "Before doing so, perform a strict Completion Audit:\n\n"
        "### Completion Audit\n"
        "1. Derive concrete requirements from the objective and any referenced files.\n"
        "2. Preserve the original scope - do not redefine success around what is already done.\n"
        "3. For every explicit requirement, identify authoritative evidence (test output, file "
        "content, command result).\n"
        "4. Treat tests, manifests, and verifiers as evidence only after confirming they actually "
        "cover the requirement.\n"
        "5. Treat uncertain or indirect evidence as \"not achieved\".\n"
        "6. The audit must PROVE completion, not merely fail to find remaining work.\n\n"
        "### Blocked Audit\n"
        "If you encounter an obstacle you genuinely cannot overcome:\n"
        "- Do NOT mark blocked on the first encounter.\n"
        "- The same blocking condition must persist for at least 3 consecutive continuation turns "
        "before you may mark blocked.\n"
        "- \"Difficult\", \"slow\", or \"partially incomplete\" is NOT blocked.\n"
        "- If blocked, use the GoalTool with status \"blocked\" and a clear reason.\n\n"
        "Resume working now.\n"
        "</goal-steering>"
    )


def build_budget_limit_prompt(g: GoalState) -> str:
    elapsed = format_goal_elapsed(get_active_elapsed_s(g))
    if g.token_budget is not None:
        tokens_line = f"- Tokens used: {g.tokens_used} / {g.token_budget}"
    else:
        tokens_line = f"- Tokens used: {g.tokens_used}"
    return (
        "<goal-steering type=\"budget_limit\">\n"
        "## Token Budget Reached\n\n"
        "Your token budget for this goal has been exhausted.\n\n"
        f"- Goal: {g.objective}\n"
        f"{tokens_line}\n"
        f"- Active time: {elapsed}\n\n"
        "**Stop all substantive work immediately.** Do NOT start new file edits, tool calls, or "
        "explorations.\n\n"
        "Instead, provide a brief summary:\n"
        "1. What has been accomplished so far.\n"
        "2. What remains to be done.\n"
        "3. Any blockers or issues encountered.\n\n"
        "Then use the GoalTool to mark the goal as complete (if truly done) or leave it in its "
        "current state for the user to decide.\n"
        "</goal-steering>"
    )


def build_objective_updated_prompt(new_objective: str, previous_objective: str | None = None) -> str:
    prev_line = f"[Previous objective: {previous_objective}]\n" if previous_objective else ""
    return (
        "<goal-steering type=\"objective_updated\">\n"
        "The user has updated the active goal.\n"
        f"{prev_line}"
        f"New objective: {new_objective}\n\n"
        "Acknowledge the updated objective and begin working towards it. All previous progress "
        "that is still relevant should be preserved, but the new objective takes priority.\n\n"
        "Follow the same Completion Audit and Blocked Audit rules described in prior goal-steering "
        "messages.\n"
        "</goal-steering>"
    )


def build_goal_context_block(g: GoalState) -> str:
    """系统提示注入的压缩快照。对应原版 buildGoalContextBlock。"""
    elapsed_ms = int(get_active_elapsed_s(g) * 1000)
    elapsed = format_goal_elapsed(get_active_elapsed_s(g))
    budget_attr = f' budget="{g.token_budget}"' if g.token_budget is not None else ""
    return (
        f'<active-goal status="{g.status}" elapsed="{elapsed}" elapsed_ms="{elapsed_ms}" '
        f'tokens="{g.tokens_used}"{budget_attr} turns="{g.turns_executed}">\n'
        f"{g.objective}\n"
        "</active-goal>"
    )


def get_continuation_for_active(g: GoalState) -> str | None:
    """引擎每轮结束后调用:返回应注入的 continuation prompt,或 None(不继续)。
    对应原版 useGoalContinuation 的决策(不含 UI/queue 细节)。"""
    from ccp.services.goal.state import MAX_GOAL_TURNS, mark_goal_max_turns_reached

    if g.status == "budget_limited":
        return build_budget_limit_prompt(g)  # 注入一次(调用方负责只发一次)
    if g.status != "active":
        return None
    if g.turns_executed >= MAX_GOAL_TURNS:
        mark_goal_max_turns_reached()
        return None
    return build_continuation_prompt(g)
