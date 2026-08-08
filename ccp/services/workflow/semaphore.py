"""可取消的异步信号量。对应原版 semaphore + AbortSignal 协作。

asyncio.Semaphore 不支持"取消时把等待者踢出",故自实现:用 asyncio.Future 队列,
cancel_event.set() 时把所有等待中的 Future reject(抛 WorkflowAbortedError)。
"""

from __future__ import annotations

import asyncio
from collections import deque

from ccp.services.workflow.types import WorkflowAbortedError


class CancelSemaphore:
    """并发上限信号量 + 取消传播。"""

    def __init__(self, max_concurrency: int):
        self._max = max(1, max_concurrency)
        self._value = self._max
        self._waiters: deque[asyncio.Future] = deque()

    @property
    def max(self) -> int:
        return self._max

    async def acquire(self, cancel_event: asyncio.Event | None = None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise WorkflowAbortedError("workflow aborted before acquiring semaphore")
        if self._value > 0 and not self._waiters:
            self._value -= 1
            return
        # 排队等待
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._waiters.append(fut)
        if cancel_event is None:
            await fut
            return
        # P5-1 修复:原用 cancel_event.add_done_callback/remove_done_callback,但
        # asyncio.Event 无此二方法(系 Future API)-> 任何需排队的 acquire 抛
        # AttributeError。改用 asyncio.wait 竞速 future 与 cancel_event.wait()。
        wait_task = asyncio.ensure_future(cancel_event.wait())
        try:
            done, _ = await asyncio.wait(
                {fut, wait_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if fut in done:
                await fut  # release 解除(或 cancel_all 已 reject -> raise)
                return
            # cancel_event 先就绪 -> 取消等待
            if fut in self._waiters:
                self._waiters.remove(fut)
            if not fut.done():
                fut.set_exception(
                    WorkflowAbortedError("aborted while waiting for semaphore")
                )
            await fut  # raise
        finally:
            if not wait_task.done():
                wait_task.cancel()

    def release(self) -> None:
        self._value += 1
        while self._waiters:
            fut = self._waiters.popleft()
            if fut.done():
                # 已被取消/拒绝,跳过
                self._value -= 1
                continue
            self._value -= 1
            fut.set_result(None)
            return

    def cancel_all(self) -> None:
        """取消所有等待者(kill 时调用)。"""
        while self._waiters:
            fut = self._waiters.popleft()
            if not fut.done():
                fut.set_exception(WorkflowAbortedError("workflow killed"))
