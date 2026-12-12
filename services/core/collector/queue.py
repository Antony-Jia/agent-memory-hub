from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Generic, TypeVar

T = TypeVar("T")


class BatchQueue(Generic[T]):
    """Small asynchronous batch queue used between collectors and SQLite writes."""

    def __init__(self, batch_size: int = 200, flush_interval: float = 0.5):
        self.batch_size = batch_size
        self.flush_interval = flush_interval
        self.queue: asyncio.Queue[T] = asyncio.Queue()
        self._stop = asyncio.Event()

    async def put(self, item: T) -> None:
        await self.queue.put(item)

    async def run(self, writer: Callable[[list[T]], Awaitable[None]]) -> None:
        batch: list[T] = []
        while not self._stop.is_set():
            try:
                item = await asyncio.wait_for(self.queue.get(), timeout=self.flush_interval)
                batch.append(item)
                while len(batch) < self.batch_size:
                    try:
                        batch.append(self.queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break
                if batch:
                    await writer(batch)
                    batch.clear()
            except asyncio.TimeoutError:
                if batch:
                    await writer(batch)
                    batch.clear()
        while not self.queue.empty():
            batch.append(self.queue.get_nowait())
        if batch:
            await writer(batch)

    def stop(self) -> None:
        self._stop.set()
