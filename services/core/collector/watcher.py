from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from watchfiles import awatch

from services.core.collector.service import CollectorService

logger = logging.getLogger(__name__)


class SourceWatcher:
    """Filesystem watcher that triggers debounced incremental source syncs."""

    def __init__(self, collector: CollectorService, debounce_seconds: float = 0.5):
        self.collector = collector
        self.debounce_seconds = debounce_seconds
        self._stop = asyncio.Event()

    async def watch_source(self, source_id: str) -> None:
        source = self.collector.store.get_source(source_id)
        if not source or not source.get("root_path"):
            raise ValueError("source has no root path")
        root = Path(source["root_path"]).expanduser()
        while not root.exists() and not self._stop.is_set():
            await asyncio.sleep(1)
        if self._stop.is_set():
            return
        last_sync = 0.0
        async for changes in awatch(root, recursive=True, stop_event=self._stop):
            if self._stop.is_set():
                break
            if not any(str(path).endswith((".jsonl", ".json")) for _, path in changes):
                continue
            now = time.monotonic()
            if now - last_sync < self.debounce_seconds:
                await asyncio.sleep(self.debounce_seconds - (now - last_sync))
            try:
                await asyncio.to_thread(self.collector.sync_source, source_id)
                last_sync = time.monotonic()
            except Exception:
                logger.exception("incremental sync failed for source %s", source_id)
        logger.info("watcher stopped for %s", root)

    def stop(self) -> None:
        self._stop.set()
