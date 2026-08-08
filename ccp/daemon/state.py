"""Daemon 状态。对应原版 src/daemon/state.ts。"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class WorkerInfo:
    worker_id: str
    session_id: str
    started_at: float = field(default_factory=time.time)
    status: str = "running"  # running|done|failed


@dataclass
class DaemonState:
    """对应原版 daemon state:活跃 worker + 计数。"""

    workers: dict[str, WorkerInfo] = field(default_factory=dict)
    query_count: int = 0
    started_at: float = field(default_factory=time.time)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def register_worker(self, worker: WorkerInfo) -> None:
        with self._lock:
            self.workers[worker.worker_id] = worker

    def finish_worker(self, worker_id: str, status: str = "done") -> None:
        with self._lock:
            w = self.workers.get(worker_id)
            if w:
                w.status = status

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for w in self.workers.values() if w.status == "running")

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "query_count": self.query_count,
                "active_workers": self.active_count(),
                "workers": [
                    {"worker_id": w.worker_id, "session_id": w.session_id, "status": w.status}
                    for w in self.workers.values()
                ],
                "uptime_s": time.time() - self.started_at,
            }
