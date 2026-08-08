"""Goal 状态机。对应原版 src/services/goal/goalState.ts。

纯函数 mutators(无 FS/网络),per-session Map<sessionId, GoalState>。
持久化由 storage.py 负责;此处只管内存状态。
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Literal

GoalStatus = Literal[
    "active", "paused", "blocked", "budget_limited", "usage_limited", "max_turns", "complete"
]

MAX_GOAL_TURNS = 150
BLOCKED_CONSECUTIVE_THRESHOLD = 3
MAX_OBJECTIVE_CHARS = 4000
MAX_DISPLAY_CHARS = 80

_SESSION_GOALS: dict[str, "GoalState"] = {}
_DEFAULT_SESSION = "default"


@dataclass
class GoalState:
    objective: str
    status: GoalStatus = "active"
    token_budget: int | None = None
    tokens_used: int = 0
    start_time: float = 0.0  # epoch s,reset on resume
    paused_at: float | None = None
    accumulated_active_s: float = 0.0
    blocked_attempts: int = 0
    last_block_reason: str | None = None
    created_at: float = 0.0
    updated_at: float = 0.0
    turns_executed: int = 0

    def to_dict(self) -> dict:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "GoalState":
        return GoalState(**{k: d.get(k) for k in GoalState.__dataclass_fields__})


def _now() -> float:
    return time.time()


def _session(session_id: str | None) -> str:
    return session_id or _DEFAULT_SESSION


def get_active_elapsed_s(goal: GoalState) -> float:
    """对应原版 getActiveElapsedMs(秒版)。active 且未暂停才累加当前区间。"""
    extra = (_now() - goal.start_time) if goal.status == "active" and goal.paused_at is None else 0.0
    return goal.accumulated_active_s + (extra if extra > 0 else 0.0)


# ============================================================================
# mutators
# ============================================================================
def set_goal(objective: str, *, token_budget: int | None = None, session_id: str | None = None) -> GoalState:
    """新建目标,整体替换(计数清零)。token_budget 须有限正数,否则 None。"""
    obj = (objective or "").strip()
    budget = token_budget if (isinstance(token_budget, (int, float)) and token_budget > 0) else None
    now = _now()
    g = GoalState(
        objective=obj,
        status="active",
        token_budget=budget,
        tokens_used=0,
        start_time=now,
        paused_at=None,
        accumulated_active_s=0.0,
        blocked_attempts=0,
        last_block_reason=None,
        created_at=now,
        updated_at=now,
        turns_executed=0,
    )
    _SESSION_GOALS[_session(session_id)] = g
    return g


def get_goal(session_id: str | None = None) -> GoalState | None:
    return _SESSION_GOALS.get(_session(session_id))


def clear_goal(session_id: str | None = None) -> bool:
    sid = _session(session_id)
    had = sid in _SESSION_GOALS
    _SESSION_GOALS.pop(sid, None)
    return had


def pause_goal(session_id: str | None = None) -> GoalState | None:
    g = get_goal(session_id)
    if g is None or g.status != "active":
        return None
    g.accumulated_active_s += max(0.0, _now() - g.start_time)
    g.paused_at = _now()
    g.status = "paused"
    g.updated_at = _now()
    return g


def resume_goal(session_id: str | None = None) -> GoalState | None:
    g = get_goal(session_id)
    if g is None or g.status != "paused":
        return None
    g.start_time = _now()
    g.paused_at = None
    g.status = "active"
    g.blocked_attempts = 0
    g.last_block_reason = None
    g.updated_at = _now()
    return g


def mark_goal_max_turns_reached(session_id: str | None = None) -> GoalState | None:
    g = get_goal(session_id)
    if g is None or g.status != "active":
        return None
    if g.turns_executed < MAX_GOAL_TURNS:
        return None
    g.status = "max_turns"
    g.updated_at = _now()
    return g


def continue_goal_from_max_turns(session_id: str | None = None) -> GoalState | None:
    g = get_goal(session_id)
    if g is None or g.status != "max_turns":
        return None
    g.turns_executed = 0
    g.status = "active"
    g.start_time = _now()
    g.paused_at = None
    g.blocked_attempts = 0
    g.last_block_reason = None
    g.updated_at = _now()
    return g


def complete_goal(session_id: str | None = None) -> GoalState | None:
    g = get_goal(session_id)
    if g is None:
        return None
    if g.status == "active" and g.paused_at is None:
        g.accumulated_active_s += max(0.0, _now() - g.start_time)
    g.status = "complete"
    g.updated_at = _now()
    return g


def update_goal_tokens(delta: int, session_id: str | None = None) -> GoalState | None:
    g = get_goal(session_id)
    if g is None or g.status != "active":
        return None
    if not isinstance(delta, (int, float)) or delta <= 0:
        return g
    g.tokens_used += int(delta)
    if g.token_budget is not None and g.tokens_used >= g.token_budget:
        g.status = "budget_limited"
    g.updated_at = _now()
    return g


def mark_usage_limited(session_id: str | None = None) -> GoalState | None:
    g = get_goal(session_id)
    if g is None or g.status != "active":
        return None
    g.status = "usage_limited"
    g.updated_at = _now()
    return g


def increment_goal_turns(session_id: str | None = None) -> int:
    g = get_goal(session_id)
    if g is None:
        return 0
    g.turns_executed += 1
    g.updated_at = _now()
    return g.turns_executed


def record_blocked_attempt(reason: str, session_id: str | None = None) -> dict | None:
    g = get_goal(session_id)
    if g is None or g.status != "active":
        return None
    norm = (reason or "unspecified blocker").strip().lower()
    if g.last_block_reason and g.last_block_reason != norm:
        g.blocked_attempts = 0
    g.last_block_reason = norm
    g.blocked_attempts += 1
    if g.blocked_attempts >= BLOCKED_CONSECUTIVE_THRESHOLD:
        g.status = "blocked"
    g.updated_at = _now()
    return {"status": g.status, "attempts": g.blocked_attempts}


# ============================================================================
# 测试/恢复用
# ============================================================================
def _clear_all_goals_for_testing() -> None:
    _SESSION_GOALS.clear()


def _set_goal_from_persisted_state(state: GoalState | dict, session_id: str | None = None) -> None:
    g = state if isinstance(state, GoalState) else GoalState.from_dict(state)
    _SESSION_GOALS[_session(session_id)] = g


def format_goal_elapsed(elapsed_s: float) -> str:
    """对应原版 formatGoalElapsed(Xm Ys)。"""
    total = int(elapsed_s)
    minutes = total // 60
    seconds = total % 60
    if minutes == 0:
        return f"{seconds}s"
    return f"{minutes}m {seconds}s"


def truncate_for_display(objective: str) -> str:
    """首行,截到 80 字符 + …。"""
    first = (objective or "").split("\n", 1)[0]
    if len(first) > MAX_DISPLAY_CHARS:
        return first[:MAX_DISPLAY_CHARS] + "…"
    return first


_STATUS_LABELS = {
    "active": "Active",
    "paused": "Paused",
    "blocked": "Blocked",
    "budget_limited": "Budget Limited",
    "usage_limited": "Usage Limited",
    "max_turns": "Max Turns Reached",
    "complete": "Complete",
}


def format_goal_status(g: GoalState) -> str:
    """对应原版 formatGoalStatus。"""
    lines = [
        f"Goal: {g.objective}",
        f"Status: {_STATUS_LABELS.get(g.status, g.status)}",
        f"Time: {format_goal_elapsed(get_active_elapsed_s(g))}",
    ]
    if g.token_budget is not None:
        lines.append(f"Tokens: {g.tokens_used} / {g.token_budget}")
    else:
        lines.append(f"Tokens: {g.tokens_used}")
    lines.append(f"Continuation turns: {g.turns_executed}")
    if g.status == "max_turns":
        lines.append(
            f"Hint: Max continuation turns reached ({MAX_GOAL_TURNS}). "
            f"Run `/goal continue` to reset and continue."
        )
    return "\n".join(lines)
