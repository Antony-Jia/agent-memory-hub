from typing import Any

from pydantic import BaseModel, Field

from .events import utcnow
from datetime import datetime


class ContextPackage(BaseModel):
    version: int = 1
    task: dict[str, Any] = Field(default_factory=dict)
    canvas: dict[str, Any] = Field(default_factory=dict)
    project: dict[str, Any] = Field(default_factory=dict)
    completed: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    failed_attempts: list[str] = Field(default_factory=list)
    attempts: list[dict[str, Any]] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
    artifacts: list[dict[str, Any]] = Field(default_factory=list)
    source_sessions: list[dict[str, Any]] = Field(default_factory=list)
    recommended_next_action: str = ""
    generation: dict[str, Any] = Field(default_factory=dict)
    selection: dict[str, Any] = Field(default_factory=dict)
    claims: list[dict[str, Any]] = Field(default_factory=list)
    budget: dict[str, Any] = Field(default_factory=dict)
    omitted: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    coverage: dict[str, Any] = Field(default_factory=dict)
    parent_handoff_id: str | None = None
    input_hash: str | None = None
    content_hash: str | None = None
    source_hash: str | None = None
    generation_hash: str | None = None
    generated_at: datetime = Field(default_factory=utcnow)


class HandoffRecord(BaseModel):
    id: str | None = None
    task_id: str | None = None
    project_id: str | None = None
    source_session_id: str | None = None
    target_agent: str | None = None
    package_version: int = 1
    content_json: dict[str, Any]
    content_markdown: str
