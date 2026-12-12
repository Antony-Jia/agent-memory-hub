from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class EventType(StrEnum):
    SESSION_START = "session.start"
    SESSION_UPDATE = "session.update"
    SESSION_END = "session.end"
    USER_MESSAGE = "user.message"
    ASSISTANT_MESSAGE = "assistant.message"
    TOOL_CALL = "tool.call"
    TOOL_RESULT = "tool.result"
    TOOL_ERROR = "tool.error"
    COMMAND_EXEC = "command.exec"
    FILE_READ = "file.read"
    FILE_WRITE = "file.write"
    FILE_DELETE = "file.delete"
    MCP_CALL = "mcp.call"
    SKILL_LOAD = "skill.load"
    MODEL_CHANGE = "model.change"
    CONTEXT_COMPACT = "context.compact"
    TASK_COMPLETE = "task.complete"
    TASK_FAILED = "task.failed"
    ARTIFACT_CREATED = "artifact.created"
    USAGE_RECORDED = "usage.recorded"
    UNKNOWN = "unknown"


class AgentEvent(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    source: str
    source_session_id: str
    source_event_id: str | None = None
    sequence_no: int | None = None
    task_id: str | None = None
    project_id: str | None = None
    timestamp: datetime
    type: str
    actor: str
    parent_event_id: str | None = None
    tool_name: str | None = None
    tool_call_id: str | None = None
    model: str | None = None
    provider: str | None = None
    cwd: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    usage: dict[str, Any] | None = None
    source_ref: str | None = None
    schema_version: int = 1

    def payload_hash(self) -> str:
        return stable_payload_hash(self.model_dump(mode="json", exclude={"id"}))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_timestamp(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        if value > 10_000_000_000:
            value = value / 1000
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return utcnow()


def stable_payload_hash(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def stable_source_event_id(source_session_id: str, sequence: int, payload: Any) -> str:
    digest = stable_payload_hash(payload)[:16]
    return f"{source_session_id}:{sequence}:{digest}"


def text_from_payload(payload: Any) -> str:
    if payload is None:
        return ""
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        if str(payload.get("type") or "").lower() in {"thinking", "reasoning", "chain_of_thought"}:
            return ""
        for key in ("extracted_text", "text", "content", "message", "input", "output", "title", "command"):
            if key in payload:
                nested = text_from_payload(payload.get(key))
                if nested:
                    return nested
        parts: list[str] = []
        hidden_keys = {"thinking", "reasoning", "chain_of_thought", "thought", "internal_reasoning"}
        for key, value in payload.items():
            if str(key).lower() in hidden_keys:
                continue
            if isinstance(value, str):
                parts.append(value)
            elif isinstance(value, (dict, list)):
                nested = text_from_payload(value)
                if nested:
                    parts.append(nested)
        return "\n".join(parts)
    if isinstance(payload, list):
        return "\n".join(filter(None, (text_from_payload(item) for item in payload)))
    return ""
