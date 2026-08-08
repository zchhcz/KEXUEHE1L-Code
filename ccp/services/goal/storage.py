"""Goal 持久化。对应原版 src/services/goal/goalStorage.ts + sessionStorage.ts(saveGoal/clearGoalEntry)。

goal 状态写入 JSONL transcript(每变更 append 一条 goal 条目;clear 写 goal-cleared 墓碑)。
读取:扫描 JSONL,最后一条 goal 胜,goal-cleared 删除。
"""

from __future__ import annotations

import json
from pathlib import Path

from ccp.services.goal.state import GoalState, _set_goal_from_persisted_state, get_goal


def _append_entry(transcript_path: str, entry: dict) -> None:
    try:
        p = Path(transcript_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


def persist_current_goal(session_id: str | None, transcript_path: str | None) -> None:
    """把当前 goal 状态 append 到 transcript。无 goal 则 no-op。"""
    g = get_goal(session_id)
    if g is None or not transcript_path:
        return
    _append_entry(transcript_path, {
        "type": "goal",
        "sessionId": session_id or "default",
        "state": g.to_dict(),
        "timestamp": _now_iso(),
    })


def persist_goal_clear(session_id: str | None, transcript_path: str | None) -> None:
    """写 goal-cleared 墓碑。"""
    if not transcript_path:
        return
    _append_entry(transcript_path, {
        "type": "goal-cleared",
        "sessionId": session_id or "default",
        "timestamp": _now_iso(),
    })


def load_goals_from_transcript(transcript_path: str) -> dict[str, GoalState]:
    """扫描 JSONL,返回 {sessionId: GoalState}(最后 goal 胜,goal-cleared 删除)。"""
    goals: dict[str, GoalState] = {}
    p = Path(transcript_path)
    if not p.exists():
        return goals
    try:
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                t = entry.get("type")
                sid = entry.get("sessionId", "default")
                if t == "goal":
                    state = entry.get("state")
                    if isinstance(state, dict):
                        goals[sid] = GoalState.from_dict(state)
                elif t == "goal-cleared":
                    goals.pop(sid, None)
    except OSError:
        pass
    return goals


def hydrate_goal_from_transcript(
    transcript_path: str, session_id: str | None = None
) -> GoalState | None:
    """从 transcript 恢复 goal(--resume 时调用)。"""
    goals = load_goals_from_transcript(transcript_path)
    sid = session_id or "default"
    g = goals.get(sid)
    if g is not None:
        _set_goal_from_persisted_state(g, session_id)
    return g


def _now_iso() -> str:
    import datetime

    return datetime.datetime.now().isoformat()
