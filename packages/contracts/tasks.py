from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from .events import utcnow


class Task(BaseModel):
    id: str | None = None
    title: str
    objective: str | None = None
    project_id: str | None = None
    status: Literal["pending", "active", "completed", "failed", "archived"] = "active"
    priority: int = 0
    confidence: float = 1.0
    source: str = "manual"
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utcnow)


class TaskSessionLink(BaseModel):
    task_id: str
    session_id: str
    relation_type: str = "participant"
    confidence: float = 1.0
