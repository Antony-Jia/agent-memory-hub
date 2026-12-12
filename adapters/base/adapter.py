from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from packages.contracts.events import AgentEvent
from packages.contracts.sessions import AgentSource


class Adapter(ABC):
    provider: str
    surface: str = "cli"
    parser_version: str = "1"

    @abstractmethod
    def detect(self) -> list[AgentSource]:
        """Return discovered local data sources without mutating them."""

    @abstractmethod
    def iter_session_files(self, root: str | Path) -> list[Path]:
        """Return historical files that can be imported."""

    @abstractmethod
    def normalize(self, record: dict[str, Any], *, source_session_id: str, sequence: int, source_ref: str) -> list[AgentEvent]:
        """Convert one raw record into zero or more unified events."""

    def supported_event_types(self) -> list[str]:
        return []
