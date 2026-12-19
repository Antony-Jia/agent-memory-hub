from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from .events import utcnow

MemoryKind = Literal["preference", "fact", "decision", "constraint", "progress", "failure", "procedure"]
MemoryScope = Literal["global", "project", "task"]
MemoryState = Literal["candidate", "confirmed", "rejected", "superseded", "expired", "archived"]
EvidenceRole = Literal["user", "agent", "tool", "human", "model"]


class MemoryEvidence(BaseModel):
    id: str | None = None
    memory_id: str | None = None
    revision: int | None = None
    session_id: str | None = None
    event_id: str | None = None
    role: EvidenceRole = "human"
    quote: str
    start_offset: int | None = None
    end_offset: int | None = None
    content_hash: str | None = None
    note: str | None = None


class MemoryRevision(BaseModel):
    memory_id: str
    revision: int
    content: str
    reason: str | None = None
    applies_when: str | None = None
    future_effect: str | None = None
    rationale: str | None = None
    supersedes_candidate: str | None = None
    origin: str = "manual"
    reviewer: str | None = None
    created_at: datetime | None = None
    evidence: list[MemoryEvidence] = Field(default_factory=list)


class Memory(BaseModel):
    id: str
    scope: MemoryScope
    scope_id: str
    kind: MemoryKind
    subject: str
    current_revision: int
    state: MemoryState
    expires_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    content: str = ""
    reason: str | None = None
    applies_when: str | None = None
    future_effect: str | None = None
    rationale: str | None = None
    supersedes_candidate: str | None = None
    evidence: list[MemoryEvidence] = Field(default_factory=list)
    conflicts: list[dict[str, Any]] = Field(default_factory=list)
    supersedes: list[str] = Field(default_factory=list)


class MemorySelection(BaseModel):
    session_id: str
    branch_event_ids: list[str] | None = None
    start_event_id: str | None = None
    end_event_id: str | None = None


class MemoryRunRequest(BaseModel):
    task_id: str | None = None
    canvas_id: str | None = None
    canvas_revision: int | None = None
    output_node_id: str | None = None
    target_scope: MemoryScope | None = None
    persist: bool = True
    max_llm_calls: int | None = None
    selections: list[MemorySelection] = Field(default_factory=list)
    mode: Literal["local", "remote"] = "local"
    request_id: str | None = None
    selection_id: str | None = None
    selection_hash: str | None = None
    use_confirmed_selection: bool = False


class MemoryReviewRequest(BaseModel):
    action: Literal["confirm", "reject", "supersede", "keep", "archive", "reopen"]
    expected_revision: int
    related_ids: list[str] = Field(default_factory=list)
    reason: str | None = None
