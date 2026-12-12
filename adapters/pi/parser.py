from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from adapters.base.jsonl import read_jsonl_increment
from packages.contracts.events import AgentEvent, EventType, parse_timestamp, stable_source_event_id, text_from_payload


def _first(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None


def _nested(record: dict[str, Any]) -> dict[str, Any]:
    message = record.get("message")
    return message if isinstance(message, dict) else record


def content_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                if item.get("type") in {"text", "input_text", "output_text"}:
                    parts.append(str(item.get("text") or ""))
                elif item.get("type") in {"image", "image_url", "input_image", "file", "input_file"}:
                    reference = item.get("path") or item.get("url") or item.get("image_url") or item.get("file_path") or item.get("name") or item.get("type")
                    parts.append(f"[{item.get('type')}: {reference}]")
                elif item.get("type") in {"thinking", "reasoning", "chain_of_thought"}:
                    continue
                else:
                    nested = content_text(item.get("content") or item.get("text"))
                    if nested:
                        parts.append(nested)
        return "\n".join(part for part in parts if part)
    if isinstance(value, dict):
        return content_text(value.get("content") or value.get("text") or value.get("message"))
    return ""


def tool_event_type(tool_name: str) -> EventType:
    lowered = tool_name.lower()
    if any(part in lowered for part in ("shell", "command", "bash", "exec", "run_")):
        return EventType.COMMAND_EXEC
    if any(part in lowered for part in ("write", "edit", "patch", "create")):
        return EventType.FILE_WRITE
    if "read" in lowered or "open" in lowered:
        return EventType.FILE_READ
    if "delete" in lowered or "remove" in lowered:
        return EventType.FILE_DELETE
    if "mcp" in lowered:
        return EventType.MCP_CALL
    return EventType.TOOL_CALL


class PiParser:
    parser_version = "2"

    def read_file(self, path: str | Path, offset: int = 0):
        return read_jsonl_increment(path, offset)

    def session_id_for_file(self, path: str | Path, records: Iterable[dict[str, Any]]) -> str:
        for record in records:
            session = record.get("session") if isinstance(record.get("session"), dict) else {}
            candidates = (
                record.get("session_id"),
                record.get("sessionId"),
                record.get("conversation_id"),
                session.get("id"),
                session.get("session_id"),
                record.get("id") if record.get("type") == "session" else None,
            )
            for value in candidates:
                if value:
                    return str(value)
        return Path(path).stem

    def normalize_file(
        self,
        records: list[dict[str, Any]],
        *,
        path: str | Path,
        start_sequence: int = 0,
        source_session_id: str | None = None,
        line_numbers: list[int] | None = None,
    ) -> tuple[str, list[AgentEvent]]:
        session_id = source_session_id or self.session_id_for_file(path, records)
        events: list[AgentEvent] = []
        for record_index, record in enumerate(records):
            line_number = line_numbers[record_index] if line_numbers and record_index < len(line_numbers) else record_index + 1
            index = start_sequence + line_number - 1
            normalized = self.normalize(record, source_session_id=session_id, sequence=index, source_ref=f"{path}:{start_sequence + line_number}")
            for event in normalized:
                if event.sequence_no is None:
                    event.sequence_no = index
            events.extend(normalized)
        return session_id, events

    def normalize(self, record: dict[str, Any], *, source_session_id: str, sequence: int, source_ref: str) -> list[AgentEvent]:
        raw_type = str(record.get("type") or record.get("event") or "unknown")
        source_event_id = str(record.get("id") or record.get("event_id") or stable_source_event_id(source_session_id, sequence, record))
        parent_id = record.get("parentId") or record.get("parent_id")
        timestamp = parse_timestamp(_first(record, "timestamp", "time", "created_at", "createdAt"))
        cwd = _first(record, "cwd", "workdir", "working_directory", "workspace", "project_path")
        model = _first(record, "model", "model_name", "modelName")
        provider = _first(record, "provider", "model_provider") or "pi"
        base = {
            "source": "pi",
            "source_session_id": source_session_id,
            "source_event_id": source_event_id,
            "timestamp": timestamp,
            "parent_event_id": str(parent_id) if parent_id else None,
            "model": str(model) if model else None,
            "provider": str(provider) if provider else None,
            "cwd": str(cwd) if cwd else None,
            "payload": record,
            "source_ref": source_ref,
        }
        events: list[AgentEvent] = []

        if raw_type == "session":
            subtype = str(record.get("subtype") or record.get("event") or "start").lower()
            if subtype in {"start", "new", "created"}:
                event_type = EventType.SESSION_START
            elif subtype in {"end", "ended", "stop", "stopped", "complete", "completed"}:
                event_type = EventType.SESSION_END
            else:
                event_type = EventType.SESSION_UPDATE
            events.append(AgentEvent(type=event_type.value, actor="system", **base))
        elif raw_type == "message":
            message = _nested(record)
            role = str(message.get("role") or record.get("role") or "assistant")
            actor = "user" if role == "user" else "tool" if role == "tool" else "assistant"
            if role == "user":
                event_type = EventType.USER_MESSAGE
            elif role in {"tool", "function"}:
                event_type = EventType.TOOL_RESULT
            elif role == "system":
                event_type = EventType.SESSION_UPDATE
                actor = "system"
            else:
                event_type = EventType.ASSISTANT_MESSAGE
            payload = dict(record)
            payload["extracted_text"] = content_text(message.get("content") or message)
            events.append(
                AgentEvent(
                    type=event_type.value,
                    actor=actor,
                    tool_name=str(_first(message, "name", "tool_name", "tool") or "") or None,
                    tool_call_id=str(_first(message, "tool_call_id", "call_id") or "") or None,
                    **{**base, "payload": payload},
                )
            )
            events.extend(self._tool_call_events(message, base, source_event_id))
        elif raw_type in {"model_change", "thinking_level_change"}:
            events.append(AgentEvent(type=EventType.MODEL_CHANGE.value, actor="system", **base))
        elif raw_type == "usage":
            usage = record.get("usage") if isinstance(record.get("usage"), dict) else record
            events.append(
                AgentEvent(type=EventType.USAGE_RECORDED.value, actor="system", usage=usage, **base)
            )
        elif raw_type in {"compaction", "compact", "branch_summary"}:
            events.append(AgentEvent(type=EventType.CONTEXT_COMPACT.value, actor="system", **base))
        elif raw_type in {"label", "custom"}:
            custom_name = str(record.get("name") or record.get("subtype") or "").lower()
            event_type = EventType.SKILL_LOAD if "skill" in custom_name and ("load" in custom_name or "use" in custom_name) else EventType.SESSION_UPDATE
            events.append(AgentEvent(type=event_type.value, actor="system", **base))
        elif raw_type in {"skill_load", "skill.load"}:
            events.append(AgentEvent(type=EventType.SKILL_LOAD.value, actor="system", **base))
        elif raw_type in {"tool_call", "tool_use"}:
            tool_name = str(_first(record, "name", "tool_name", "tool") or "unknown")
            events.append(
                AgentEvent(
                    type=tool_event_type(tool_name).value,
                    actor="assistant",
                    tool_name=tool_name,
                    tool_call_id=str(_first(record, "tool_call_id", "call_id") or source_event_id),
                    **base,
                )
            )
        elif raw_type in {"tool_result", "tool_error"}:
            event_type = EventType.TOOL_ERROR if raw_type == "tool_error" or record.get("error") else EventType.TOOL_RESULT
            events.append(
                AgentEvent(
                    type=event_type.value,
                    actor="tool",
                    tool_name=str(_first(record, "name", "tool_name", "tool") or "unknown"),
                    tool_call_id=str(_first(record, "tool_call_id", "call_id") or source_event_id),
                    **base,
                )
            )
        else:
            events.append(AgentEvent(type=EventType.UNKNOWN.value, actor="unknown", **base))
        return events

    def _tool_call_events(self, message: dict[str, Any], base: dict[str, Any], parent_source_event_id: str) -> list[AgentEvent]:
        calls: list[dict[str, Any]] = []
        if isinstance(message.get("tool_calls"), list):
            calls.extend(call for call in message["tool_calls"] if isinstance(call, dict))
        content = message.get("content")
        if isinstance(content, list):
            calls.extend(item for item in content if isinstance(item, dict) and item.get("type") in {"tool_use", "tool_call"})
        result: list[AgentEvent] = []
        for index, call in enumerate(calls):
            function = call.get("function") if isinstance(call.get("function"), dict) else call
            name = function.get("name") or call.get("name") or "unknown"
            arguments = function.get("arguments") or call.get("input") or call.get("args") or {}
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except json.JSONDecodeError:
                    arguments = {"raw": arguments}
            payload = {"tool_call": call, "arguments": arguments}
            tool_base = {
                key: value
                for key, value in base.items()
                if key not in {"source_event_id", "parent_event_id", "payload"}
            }
            result.append(
                AgentEvent(
                    **tool_base,
                    type=tool_event_type(str(name)).value,
                    actor="assistant",
                    source_event_id=f"{parent_source_event_id}:tool:{index}",
                    parent_event_id=parent_source_event_id,
                    tool_name=str(name),
                    tool_call_id=str(call.get("id") or call.get("tool_call_id") or f"{parent_source_event_id}:{index}"),
                    payload=payload,
                )
            )
        return result
