from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

TagDimension = Literal["purpose", "topic", "tool"]
TagScope = Literal["global", "project"]
TagObjectType = Literal["task", "memory"]


class TagSuggestRequest(BaseModel):
    object_type: TagObjectType
    object_id: str
    object_version: str | None = None
    event_ids: list[str] = Field(default_factory=list)
    mode: Literal["local", "remote"] = "local"


class TagReviewRequest(BaseModel):
    action: Literal["confirm", "reject", "add_manual", "rename", "add_alias", "merge", "undo_merge"]
    binding_id: str | None = None
    object_type: TagObjectType | None = None
    object_id: str | None = None
    object_version: str | None = None
    tag_id: str | None = None
    target_tag_id: str | None = None
    merge_id: str | None = None
    scope: TagScope = "project"
    scope_id: str | None = None
    dimension: TagDimension | None = None
    display_name: str | None = None
    alias: str | None = None
    reason: str | None = None
    evidence: list[dict[str, Any]] = Field(default_factory=list)


class TagCreateRequest(BaseModel):
    scope: TagScope = "project"
    scope_id: str
    dimension: TagDimension
    display_name: str
    aliases: list[str] = Field(default_factory=list)
