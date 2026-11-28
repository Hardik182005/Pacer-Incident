"""Concurrency slots: per-process cap on calls this process may hold open.

The trunk-wide channel cap (all processes) is enforced in Store.begin_dial;
this pool only stops one process from running more calls than it was sized for.
"""
import asyncio
from contextlib import asynccontextmanager


class SlotPool:
    def __init__(self, capacity: int):
        self.capacity = capacity
        self.in_use = 0
        self._sem = asyncio.Semaphore(capacity)

    @property
    def free(self) -> int:
        return self.capacity - self.in_use

    async def acquire(self) -> None:
        await self._sem.acquire()
        self.in_use += 1

    def release(self) -> None:
        if self.in_use <= 0:
            raise RuntimeError("SlotPool.release() without a matching acquire()")
        self.in_use -= 1
        self._sem.release()

    @asynccontextmanager
    async def slot(self):
        await self.acquire()
        try:
            yield
        finally:
            self.release()
