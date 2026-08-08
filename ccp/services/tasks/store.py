"""任务列表服务(v2)。对应原版 src/tasks.ts + packages/builtin-tools/.../Task*Tool。

结构化任务:subject/description/status/owner/blockedBy/blocks。
后台任务注册表:TaskOutput/TaskStop 操作运行中的 agent/shell。
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import asdict, dataclass, field

# ── 任务状态 ─────────────────────────────────────────────────────────────────
TASK_STATUSES = ("pending", "in_progress", "completed", "blocked")
# 'deleted' 是 TaskUpdate 的特殊动作(逻辑删除)


@dataclass
class Task:
    id: str
    subject: str
    description: str
    status: str = "pending"
    active_form: str | None = None
    owner: str | None = None
    blocked_by: list[str] = field(default_factory=list)
    blocks: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


# ── 任务存储(会话级)─────────────────────────────────────────────────────
_TASKS: dict[str, Task] = {}
_LOCK = threading.Lock()


def _new_id() -> str:
    return uuid.uuid4().hex[:8]


def create_task(subject: str, description: str, *, active_form: str | None = None,
                metadata: dict | None = None) -> Task:
    with _LOCK:
        task = Task(
            id=_new_id(), subject=subject, description=description,
            active_form=active_form, metadata=metadata or {},
        )
        _TASKS[task.id] = task
        return task


def get_task(task_id: str) -> Task | None:
    return _TASKS.get(task_id)


def list_tasks() -> list[Task]:
    return list(_TASKS.values())


def update_task(task_id: str, **fields) -> tuple[Task | None, list[str]]:
    """更新任务字段。返回 (task|None, updated_field_names)。"""
    with _LOCK:
        task = _TASKS.get(task_id)
        if task is None:
            return None, []
        updated: list[str] = []
        for k in ("subject", "description", "active_form", "owner"):
            if k in fields and fields[k] is not None:
                setattr(task, k, fields[k])
                updated.append(k)
        if "status" in fields and fields["status"] is not None:
            new_status = fields["status"]
            if new_status == "deleted":
                _TASKS.pop(task_id, None)
                updated.append("status")
                return task, updated
            if new_status in TASK_STATUSES:
                task.status = new_status
                updated.append("status")
        if "blocked_by" in fields and fields["blocked_by"] is not None:
            task.blocked_by = list(fields["blocked_by"])
            updated.append("blocked_by")
        if "blocks" in fields and fields["blocks"] is not None:
            task.blocks = list(fields["blocks"])
            updated.append("blocks")
        if "metadata" in fields and fields["metadata"] is not None:
            task.metadata.update(fields["metadata"])
            updated.append("metadata")
        task.updated_at = time.time()
        return task, updated


def clear_tasks() -> None:
    with _LOCK:
        _TASKS.clear()


# ── 后台任务注册表(TaskOutput/TaskStop 用)────────────────────────────────
# 对应原版 appState.tasks(运行中的 agent/shell 任务)


@dataclass
class BackgroundTask:
    task_id: str
    task_type: str  # 'agent' | 'shell' | 'workflow'
    status: str  # 'running' | 'completed' | 'failed' | 'cancelled'
    description: str = ""
    output: list[str] = field(default_factory=list)
    result: str | None = None
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    # 取消句柄(由创建者注入)
    cancel: object | None = None  # callable 或 asyncio.Event


_BG_TASKS: dict[str, BackgroundTask] = {}
_BG_LOCK = threading.Lock()


def register_background_task(task_id: str, task_type: str, description: str = "",
                             cancel: object | None = None) -> BackgroundTask:
    with _BG_LOCK:
        bt = BackgroundTask(task_id=task_id, task_type=task_type, status="running",
                            description=description, cancel=cancel)
        _BG_TASKS[task_id] = bt
        return bt


def get_background_task(task_id: str) -> BackgroundTask | None:
    return _BG_TASKS.get(task_id)


def append_background_output(task_id: str, chunk: str) -> None:
    with _BG_LOCK:
        bt = _BG_TASKS.get(task_id)
        if bt is not None:
            bt.output.append(chunk)


def complete_background_task(task_id: str, result: str | None = None, status: str = "completed") -> None:
    with _BG_LOCK:
        bt = _BG_TASKS.get(task_id)
        if bt is not None:
            bt.status = status
            bt.result = result
            bt.finished_at = time.time()


def stop_background_task(task_id: str) -> tuple[bool, str]:
    """停止后台任务。返回 (ok, message)。对应原版 TaskStop.call。"""
    with _BG_LOCK:
        bt = _BG_TASKS.get(task_id)
    if bt is None:
        return False, f"Task {task_id} not found"
    if bt.status != "running":
        return False, f"Task {task_id} is not running (status: {bt.status})"
    # 触发取消
    cancel = bt.cancel
    if cancel is not None:
        try:
            if hasattr(cancel, "set"):
                cancel.set()
            elif callable(cancel):
                cancel()
        except Exception:
            pass
    complete_background_task(task_id, status="cancelled")
    return True, f"Stopped {bt.task_type} task {task_id}"


def list_background_tasks() -> list[BackgroundTask]:
    return list(_BG_TASKS.values())
