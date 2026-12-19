from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

CanvasNodeType = Literal["session", "excerpt", "memory", "artifact", "note", "context"]
CanvasEdgeType = Literal["include", "reference", "exclude"]


class CanvasNode(BaseModel):
    id: str
    type: CanvasNodeType
    label: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    position: dict[str, float] = Field(default_factory=lambda: {"x": 0.0, "y": 0.0})


class CanvasEdge(BaseModel):
    id: str | None = None
    source: str
    target: str
    type: CanvasEdgeType = "include"
    pinned: bool = False


class CanvasGraph(BaseModel):
    nodes: list[CanvasNode] = Field(default_factory=list)
    edges: list[CanvasEdge] = Field(default_factory=list)
    viewport: dict[str, Any] = Field(default_factory=dict)


class CanvasSaveRequest(BaseModel):
    base_revision: int
    nodes: list[CanvasNode] = Field(default_factory=list)
    edges: list[CanvasEdge] = Field(default_factory=list)
    viewport: dict[str, Any] = Field(default_factory=dict)
    title: str | None = None
    project_id: str | None = None


class CanvasCreateTaskInput(BaseModel):
    title: str
    objective: str | None = None
    project_id: str | None = None
    session_ids: list[str] = Field(default_factory=list)


class CanvasAssociationRequest(BaseModel):
    base_revision: int
    task_id: str | None = None
    create_task: CanvasCreateTaskInput | None = None
    detach: bool = False
    remove_invalid_refs: bool = False
    request_id: str | None = None
