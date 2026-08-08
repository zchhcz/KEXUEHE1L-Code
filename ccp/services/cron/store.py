"""Cron 任务存储。对应原版 src/utils/cronTasks.ts。

durable 任务写 .claude/scheduled_tasks.json;session 任务在内存。
列表合并 durable + session。recurring 任务 7 天自动过期。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Callable

from ccp.services.cron.parser import compute_next_cron_run, parse_cron_expression

# 7 天自动过期(对应原版 DEFAULT_CRON_JITTER_CONFIG.recurringMaxAgeMs)
RECURRING_MAX_AGE_SECONDS = 7 * 24 * 60 * 60
CRON_FILE_REL = os.path.join(".claude", "scheduled_tasks.json")


@dataclass
class CronTask:
    id: str
    cron: str
    prompt: str
    created_at: float
    last_fired_at: float | None = None
    recurring: bool = True
    durable: bool = False
    permanent: bool = False
    agent_id: str | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        # durable/agent_id 运行时态不入盘
        d.pop("durable", None)
        d.pop("agent_id", None)
        return d


# 会话级内存存储(durable=false 任务)
_SESSION_TASKS: list[CronTask] = []
# 当前项目根
_PROJECT_ROOT: str | None = None


def set_project_root(cwd: str) -> None:
    global _PROJECT_ROOT
    _PROJECT_ROOT = cwd


def _root() -> str:
    return _PROJECT_ROOT or os.getcwd()


def get_cron_file_path(dir_: str | None = None) -> str:
    return os.path.join(dir_ or _root(), CRON_FILE_REL)


def read_cron_tasks(dir_: str | None = None) -> list[CronTask]:
    """读取 durable 任务。文件缺失/损坏返回空。对应原版 readCronTasks。"""
    path = get_cron_file_path(dir_)
    if not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return []
    tasks: list[CronTask] = []
    for raw in data.get("tasks", []) or []:
        try:
            tasks.append(CronTask(
                id=raw["id"], cron=raw["cron"], prompt=raw["prompt"],
                created_at=raw.get("createdAt", time.time()),
                last_fired_at=raw.get("lastFiredAt"),
                recurring=raw.get("recurring", True),
                permanent=raw.get("permanent", False),
            ))
        except (KeyError, TypeError):
            continue
    return tasks


def write_cron_tasks(tasks: list[CronTask], dir_: str | None = None) -> None:
    """覆盖写 durable 任务到 scheduled_tasks.json。对应原版 writeCronTasks。"""
    path = get_cron_file_path(dir_)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    # 入盘只保留 durable=true 的;durable/agent_id 运行时态由 to_dict strip
    payload = {"tasks": [t.to_dict() for t in tasks if t.durable]}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def add_cron_task(cron: str, prompt: str, recurring: bool, durable: bool,
                  agent_id: str | None = None) -> str:
    """新增 cron 任务。返回 job id。对应原版 addCronTask。"""
    task_id = f"cron_{uuid.uuid4().hex[:12]}"
    task = CronTask(
        id=task_id, cron=cron, prompt=prompt, created_at=time.time(),
        recurring=recurring, durable=durable, agent_id=agent_id,
    )
    if durable:
        tasks = read_cron_tasks()
        tasks.append(task)
        write_cron_tasks(tasks)
    else:
        _SESSION_TASKS.append(task)
    return task_id


def remove_cron_tasks(task_id: str) -> bool:
    """删除任务(durable + session)。返回是否删除。对应原版 removeCronTasks。"""
    removed = False
    # session
    global _SESSION_TASKS
    before = len(_SESSION_TASKS)
    _SESSION_TASKS = [t for t in _SESSION_TASKS if t.id != task_id]
    if len(_SESSION_TASKS) < before:
        removed = True
    # durable
    tasks = read_cron_tasks()
    new_tasks = [t for t in tasks if t.id != task_id]
    if len(new_tasks) < len(tasks):
        write_cron_tasks(new_tasks)
        removed = True
    return removed


def list_all_cron_tasks() -> list[CronTask]:
    """列出 durable + session 任务(过滤过期)。对应原版 listAllCronTasks。"""
    now = time.time()
    durable = read_cron_tasks()
    out: list[CronTask] = []
    for t in durable + list(_SESSION_TASKS):
        # recurring 非 permanent 任务 7 天过期
        if t.recurring and not t.permanent:
            if now - t.created_at > RECURRING_MAX_AGE_SECONDS:
                continue
        out.append(t)
    return out


def mark_cron_task_fired(task_id: str) -> None:
    """标记任务已触发(更新 last_fired_at;one-shot 删除)。对应原版 markCronTasksFired。"""
    now = time.time()
    global _SESSION_TASKS
    for i, t in enumerate(_SESSION_TASKS):
        if t.id == task_id:
            if t.recurring:
                t.last_fired_at = now
            else:
                _SESSION_TASKS.pop(i)
            return
    tasks = read_cron_tasks()
    for t in tasks:
        if t.id == task_id:
            if t.recurring:
                t.last_fired_at = now
                write_cron_tasks(tasks)
            else:
                remove_cron_tasks(task_id)
            return


# ============================================================================
# 调度器  (对应原版 cronScheduler + useScheduledTasks hook 的轮询循环)
# ============================================================================
class CronScheduler:
    """轮询 cron 任务,到点触发回调。仅 REPL 空闲时调用 tick()。

    原版用 useEffect 定时器 + isIdle 守卫;此处提供同步 tick(on_fire) 供
    REPL/引擎在空闲时驱动,避免引入后台线程与事件循环复杂度。
    """

    def __init__(self):
        self._enabled = False

    def enable(self, on: bool = True) -> None:
        self._enabled = on

    @property
    def enabled(self) -> bool:
        return self._enabled

    def tick(self, on_fire: Callable[[CronTask], None]) -> int:
        """检查到期任务并触发。返回触发数量。仅当 enabled 时生效。"""
        if not self._enabled:
            return 0
        from datetime import datetime

        fired = 0
        now_dt = datetime.now()
        for task in list_all_cron_tasks():
            fields = parse_cron_expression(task.cron)
            if fields is None:
                continue
            anchor = datetime.fromtimestamp(task.last_fired_at or task.created_at)
            nxt = compute_next_cron_run(fields, anchor)
            if nxt is None:
                continue
            if nxt <= now_dt:
                on_fire(task)
                mark_cron_task_fired(task.id)
                fired += 1
        return fired


_scheduler = CronScheduler()


def get_scheduler() -> CronScheduler:
    return _scheduler
