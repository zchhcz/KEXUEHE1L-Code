"""Worker 注册表。对应原版 src/daemon/workerRegistry.ts。

每个 worker 跑一个 QueryEngine 处理一条查询。端口用 asyncio task 模拟 worker
(原版为独立进程/线程;端口简化为同进程 asyncio task)。
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from ccp.daemon.state import DaemonState, WorkerInfo


class WorkerRegistry:
    """对应原版 workerRegistry。"""

    def __init__(self, state: DaemonState):
        self._state = state
        self._tasks: dict[str, asyncio.Task] = {}
        self._coros: dict[str, Any] = {}

    def spawn(self, engine: Any, prompt: str, *, on_event=None) -> str:
        """派生一个 worker 跑查询。返回 worker_id(不等完成)。

        有 running loop 时(如 daemon server 内)立即 create_task 后台跑;
        无 running loop 时(同步上下文)暂存协程,等 join 在调用方 loop 内调度。"""
        worker_id = "w_" + uuid.uuid4().hex[:10]
        info = WorkerInfo(worker_id=worker_id, session_id=getattr(engine, "session_id", ""))
        self._state.register_worker(info)
        self._state.query_count += 1

        async def _run() -> Any:
            try:
                events = await engine.run(prompt, on_event=on_event)
                self._state.finish_worker(worker_id, "done")
                return events
            except Exception:
                self._state.finish_worker(worker_id, "failed")
                raise

        try:
            loop = asyncio.get_running_loop()
            self._tasks[worker_id] = loop.create_task(_run())
        except RuntimeError:
            # 无 running loop:暂存协程,join 时在调用方 loop 调度
            self._coros[worker_id] = _run()
        return worker_id

    async def join(self, worker_id: str) -> Any:
        """等 worker 完成,返回结果。"""
        task = self._tasks.get(worker_id)
        if task is not None:
            return await task
        coro = self._coros.pop(worker_id, None)
        if coro is None:
            return None
        return await coro

    def list_workers(self) -> list[WorkerInfo]:
        return list(self._state.workers.values())
