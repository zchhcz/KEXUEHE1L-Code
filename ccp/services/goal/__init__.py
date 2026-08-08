"""Goal 持续驱动子系统。对应原版 src/services/goal/ + src/commands/goal/ + hooks/useGoalContinuation。

`/goal <objective>` 设置目标后,引擎跨轮自动注入 continuation prompt 驱动至完成。
状态机:active -> {paused, blocked, budget_limited, usage_limited, max_turns, complete}。
GoalTool 供模型标记 complete/blocked(经 Completion/Blocked Audit)。

模块:
- state.py     GoalState + 状态机(纯函数,per-session Map)
- storage.py   JSONL transcript 持久化(goal / goal-cleared 条目)
- prompts.py   continuation / budget_limit / objective_updated / context block
- tool.py      GoalTool(action=get|update)
"""

from ccp.services.goal.state import (
    MAX_GOAL_TURNS,
    GoalState,
    clear_goal,
    continue_goal_from_max_turns,
    complete_goal,
    get_goal,
    increment_goal_turns,
    mark_goal_max_turns_reached,
    mark_usage_limited,
    pause_goal,
    record_blocked_attempt,
    resume_goal,
    set_goal,
    update_goal_tokens,
)
from ccp.services.goal.storage import (
    hydrate_goal_from_transcript,
    persist_goal_clear,
    persist_current_goal,
)

__all__ = [
    "MAX_GOAL_TURNS",
    "GoalState",
    "set_goal",
    "get_goal",
    "clear_goal",
    "pause_goal",
    "resume_goal",
    "complete_goal",
    "update_goal_tokens",
    "mark_usage_limited",
    "increment_goal_turns",
    "record_blocked_attempt",
    "mark_goal_max_turns_reached",
    "continue_goal_from_max_turns",
    "persist_current_goal",
    "persist_goal_clear",
    "hydrate_goal_from_transcript",
]
