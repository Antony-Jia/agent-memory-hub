from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ContextPreviewRequest(BaseModel):
    task_id: str | None = None
    canvas_id: str | None = None
    canvas_revision: int | None = None
    output_node_id: str | None = None
    target_agent: str | None = None
    model: str | None = None
    purpose: str = "continue"
    budget_tokens: int = 8000
    strict: bool = False
    use_llm: bool | None = None


class BudgetInfo(BaseModel):
    requested_tokens: int
    effective_tokens: int
    actual_tokens: int
    counter: str = "estimated-unicode"
    estimated: bool = True
    strict: bool = False
    remaining_tokens: int = 0
    basis: str = "handoff body only"


class ContextPreview(BaseModel):
    preview_id: str
    input_hash: str
    content_hash: str
    source_hash: str | None = None
    generation_hash: str | None = None
    text: str
    budget: BudgetInfo
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    omitted: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    expires_at: str
    generation: dict[str, Any] = Field(default_factory=dict)


class ContextCommitRequest(BaseModel):
    preview_id: str
    input_hash: str
    content_hash: str
    request_id: str | None = None
