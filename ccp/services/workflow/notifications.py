"""运行态 -> 终态转换通知。对应原版 src/workflow/notifications.ts。

订阅 store 的 transition,running -> completed/failed/killed 时发出 host 任务通知
(对应原版 <task-notification>{TASK_TYPE:'local_workflow', ...})。
"""

from __future__ import annotations

from ccp.services.workflow.store import WorkflowStore
from ccp.services.workflow.types import RunProgress


def install_workflow_notifications(
    store: WorkflowStore,
    on_notification=None,
) -> None:
    """订阅 transition。on_notification(run) 在终态时被调用。"""
    if on_notification is None:
        return

    def _on_transition(run: RunProgress, prev_status: str) -> None:
        if prev_status == "running" and run.status in ("completed", "failed", "killed"):
            status = "completed" if run.status == "completed" else "failed"
            summary = _summarize(run)
            try:
                on_notification({
                    "TASK_ID": run.run_id,
                    "TASK_TYPE": "local_workflow",
                    "STATUS": status,
                    "SUMMARY": summary,
                    "workflow": run.workflow_name,
                })
            except Exception:
                pass

    store.subscribe(_on_transition)


def _summarize(run: RunProgress) -> str:
    from ccp.services.workflow.engine import format_value

    if run.status == "failed":
        return f"workflow {run.workflow_name} failed: {run.error or 'unknown error'}"
    if run.status == "killed":
        return f"workflow {run.workflow_name} killed"
    return f"workflow {run.workflow_name} completed: {format_value(run.return_value)}"
