"""RunProgress reducer + 内存 store。对应原版 src/workflow/store.ts + progress/store.ts。

把进度事件折叠成每运行的 RunProgress 状态。service/notifications/persistence 订阅它。
"""

from __future__ import annotations

import threading
from collections import OrderedDict

from ccp.services.workflow.types import (
    AgentDone,
    AgentProgress,
    AgentStarted,
    LogEvent,
    PhaseDone,
    PhaseStarted,
    RunDone,
    RunProgress,
    RunStarted,
)


class WorkflowStore:
    """内存运行状态 store。LRU 容量限制。"""

    MAX_RUNS = 64

    def __init__(self) -> None:
        self._runs: "OrderedDict[str, RunProgress]" = OrderedDict()
        self._lock = threading.Lock()
        self._subscribers: list = []

    # ── 订阅(transition 通知)──────────────────────────────────
    def subscribe(self, callback) -> None:
        self._subscribers.append(callback)

    def _notify_transition(self, run: RunProgress, prev_status: str) -> None:
        if prev_status == run.status:
            return
        for cb in self._subscribers:
            try:
                cb(run, prev_status)
            except Exception:
                pass

    # ── 事件折叠(reducer)──────────────────────────────────────
    def apply(self, event) -> None:
        with self._lock:
            run = self._runs.get(event.run_id)
            prev_status = run.status if run else "pending"
            if isinstance(event, RunStarted):
                run = RunProgress(
                    run_id=event.run_id,
                    workflow_name=event.workflow_name,
                    status="running",
                    meta=event.meta,
                )
                self._put(run)
            elif run is None:
                # 漏了 run_started(如 resume 直接发 agent 事件):创建占位
                run = RunProgress(run_id=event.run_id, workflow_name="workflow", status="running")
                self._put(run)
                prev_status = "pending"

            if isinstance(event, PhaseStarted):
                _upsert_phase(run, event.phase, status="running")
            elif isinstance(event, PhaseDone):
                _upsert_phase(run, event.phase, status="done")
            elif isinstance(event, AgentStarted):
                run.agents[event.agent_id] = _agent_state(
                    event.agent_id, event.label, event.phase, "running"
                )
                ph = _find_phase(run, event.phase)
                if ph is not None and event.agent_id not in ph.agents:
                    ph.agents.append(event.agent_id)
            elif isinstance(event, AgentProgress):
                a = run.agents.get(event.agent_id)
                if a is not None:
                    a.token_count = event.token_count
                    a.tool_count = event.tool_count
                    run.token_count = sum(x.token_count for x in run.agents.values())
                    run.tool_count = sum(x.tool_count for x in run.agents.values())
            elif isinstance(event, AgentDone):
                a = run.agents.get(event.agent_id)
                if a is None:
                    a = _agent_state(event.agent_id, event.label, event.phase, "ok")
                    run.agents[event.agent_id] = a
                a.status = event.result.kind if event.result.kind in ("ok", "dead", "skipped") else "ok"
                a.output = event.result.output
                a.reason = event.result.reason
                a.model = event.result.model
                a.token_count = event.result.token_count
                a.tool_count = event.result.tool_count
            elif isinstance(event, RunDone):
                run.status = event.status
                run.return_value = event.return_value
                run.error = event.error
            # LogEvent 不改状态

            run.updated_at = _now()
            self._notify_transition(run, prev_status)

    def _put(self, run: RunProgress) -> None:
        self._runs[run.run_id] = run
        self._runs.move_to_end(run.run_id)
        while len(self._runs) > self.MAX_RUNS:
            self._runs.popitem(last=False)

    # ── 查询 ──────────────────────────────────────────────────
    def get(self, run_id: str) -> RunProgress | None:
        with self._lock:
            return self._runs.get(run_id)

    def list_runs(self, *, active_only: bool = False) -> list[RunProgress]:
        with self._lock:
            runs = list(self._runs.values())
        if active_only:
            runs = [r for r in runs if r.status == "running"]
        runs.sort(key=lambda r: r.updated_at, reverse=True)
        return runs


def _upsert_phase(run: RunProgress, title: str, *, status: str) -> None:
    for ph in run.phases:
        if ph.title == title:
            ph.status = status
            return
    from ccp.services.workflow.types import PhaseState

    run.phases.append(PhaseState(title=title, status=status))


def _find_phase(run: RunProgress, title: str | None):
    if not title:
        return None
    for ph in run.phases:
        if ph.title == title:
            return ph
    return None


def _agent_state(agent_id, label, phase, status):
    from ccp.services.workflow.types import AgentState

    return AgentState(agent_id=agent_id, label=label, phase=phase, status=status)


def _now() -> float:
    import time

    return time.time()


# ============================================================================
# 面板渲染(纯文本,对应原版 Ink 面板的简化版)
# ============================================================================
def render_run_summary(run: RunProgress) -> str:
    """单运行摘要(供 /workflows 命令输出)。"""
    status_dot = {
        "running": "●", "completed": "✓", "failed": "✗", "killed": "■",
    }.get(run.status, "·")
    lines = [f"{status_dot} {run.workflow_name}#{run.run_id[-4:]} [{run.status}]"]
    for ph in run.phases:
        dot = {"done": "✓", "running": "●", "pending": "○"}.get(ph.status, "○")
        lines.append(f"    {dot} {ph.title}  ({len(ph.agents)} agents)")
    for aid in sorted(run.agents):
        a = run.agents[aid]
        dot = {"ok": "✓", "dead": "✗", "running": "●", "skipped": "○"}.get(a.status, "·")
        label = f" {a.label}" if a.label else ""
        meta = f"  {a.token_count} tok · {a.tool_count} tools" if a.status == "ok" else ""
        if a.status == "dead":
            meta = f"  dead: {a.reason or ''}"
        lines.append(f"        {dot}#{aid}{label}{meta}")
    if run.error:
        lines.append(f"    error: {run.error}")
    return "\n".join(lines)
