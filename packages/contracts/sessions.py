from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from .events import utcnow


class AgentSource(BaseModel):
    id: str | None = None
    provider: str
    surface: str = "cli"
    display_name: str
    version: str | None = None
    root_path: str | None = None
    enabled: bool = True
    status: str = "discovered"
    last_seen_at: datetime = Field(default_factory=utcnow)
    last_sync_at: datetime | None = None


class SessionInfo(BaseModel):
    source_id: str
    source_session_id: str
    title: str | None = None
    cwd: str | None = None
    project_id: str | None = None
    parent_session_id: str | None = None
    status: str = "unknown"
    active_branch_id: str | None = None
    source_path: str | None = None
    source_metadata: dict[str, Any] = Field(default_factory=dict)
