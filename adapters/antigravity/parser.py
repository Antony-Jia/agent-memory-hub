from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

from adapters.base.jsonl import read_jsonl_increment
from packages.contracts.events import AgentEvent, EventType, parse_timestamp, stable_source_event_id


def _first(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None


def _event(record: dict[str, Any]) -> dict[str, Any]:
    value = record.get("event")
    return value if isinstance(value, dict) else record


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(filter(None, (_text(item) for item in value)))
    if isinstance(value, dict):
        for key in ("text", "content", "message", "input", "output"):
            if isinstance(value.get(key), str):
                return value[key]
        hidden_keys = {"thinking", "reasoning", "chain_of_thought", "thought", "internal_reasoning"}
        metadata_keys = {
            "type", "source", "status", "created_at", "timestamp", "time", "model", "modelname", "model_name",
            "step_index", "input_tokens", "output_tokens", "cache_read_tokens", "cached_tokens", "reasoning_tokens",
            "total_tokens", "tool_calls", "truncated_fields", "media",
        }
        return "\n".join(
            filter(
                None,
                (
                    _text(item)
                    for key, item in value.items()
                    if str(key).lower() not in hidden_keys and str(key).lower() not in metadata_keys
                ),
            )
        )
    return ""


class AntigravityTranscriptParser:
    parser_version = "3"

    def read_file(self, path: str | Path, offset: int = 0):
        return read_jsonl_increment(path, offset)

    def session_id_for_file(self, path: str | Path, records: Iterable[dict[str, Any]]) -> str:
        for record in records:
            event = _event(record)
            for key in ("conversationId", "conversation_id", "session_id", "thread_id", "id"):
                if event.get(key):
                    return str(event[key])
        parts = Path(path).parts
        if "brain" in parts:
            index = parts.index("brain")
            if index + 1 < len(parts):
                return parts[index + 1]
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
        event = _event(record)
        hook_name = str(event.get("hookEventName") or "")
        raw_kind = str(event.get("type") or record.get("type") or hook_name or "unknown").lower()
        source_event_id = str(
            _first(event, "id", "event_id") or stable_source_event_id(source_session_id, sequence, record)
        )
        timestamp = parse_timestamp(
            _first(record, "received_at", "timestamp") or _first(event, "timestamp", "created_at", "time")
        )
        cwd = _first(event, "cwd", "workspace", "working_directory")
        model = _first(event, "modelName", "model", "model_name")
        parent = _first(event, "parentId", "parent_id")
        base = {
            "source": "antigravity",
            "source_session_id": source_session_id,
            "source_event_id": source_event_id,
            "timestamp": timestamp,
            "parent_event_id": str(parent) if parent else None,
            "model": str(model) if model else None,
            "provider": "google",
            "cwd": str(cwd) if cwd else None,
            "payload": record,
            "source_ref": source_ref,
        }

        if hook_name == "SessionStart" or raw_kind in {"sessionstart", "session.start"}:
            return [AgentEvent(type=EventType.SESSION_START.value, actor="system", **base)]
        if raw_kind in {"sessionend", "session.end", "stop"} or ("session" in raw_kind and "end" in raw_kind):
            return [AgentEvent(type=EventType.SESSION_END.value, actor="system", **base)]
        if hook_name == "PostInvocation" or "invocation" in raw_kind:
            usage = event.get("usage") if isinstance(event.get("usage"), dict) else None
            if usage:
                return [AgentEvent(type=EventType.USAGE_RECORDED.value, actor="system", usage=usage, **base)]
            return [AgentEvent(type=EventType.SESSION_UPDATE.value, actor="system", **base)]
        if hook_name == "PostToolUse":
            call_base = {**base, "source_event_id": f"{source_event_id}:call"}
            result_base = {**base, "source_event_id": f"{source_event_id}:result"}
            result_type = EventType.TOOL_ERROR if event.get("error") else EventType.TOOL_RESULT
            return [
                self._tool_event(event, EventType.TOOL_CALL, call_base, call_base["source_event_id"]),
                self._tool_event(event, result_type, result_base, result_base["source_event_id"]),
            ]

        if raw_kind == "user_input":
            return [self._message(EventType.USER_MESSAGE.value, "user", event, base)]
        if raw_kind == "system_message":
            return [AgentEvent(type=EventType.SESSION_UPDATE.value, actor="system", **base)]
        if raw_kind == "error_message":
            return [self._result_event(event, EventType.TOOL_ERROR, base, source_event_id)]
        if raw_kind == "checkpoint":
            return [AgentEvent(type=EventType.SESSION_UPDATE.value, actor="system", **base)]
        if raw_kind == "generic":
            event_type = EventType.TOOL_ERROR if event.get("error") else EventType.TOOL_RESULT
            return [self._result_event(event, event_type, base, source_event_id)]
        if raw_kind == "planner_response":
            events: list[AgentEvent] = []
            if _text(event):
                events.append(self._message(EventType.ASSISTANT_MESSAGE.value, "assistant", event, base))
            usage = self._usage(event)
            if usage:
                events.append(
                    AgentEvent(
                        type=EventType.USAGE_RECORDED.value,
                        actor="system",
                        usage=usage,
                        **{**base, "source_event_id": f"{source_event_id}:usage"},
                    )
                )
            tool_calls = event.get("tool_calls") if isinstance(event.get("tool_calls"), list) else []
            for tool_index, tool_call in enumerate(tool_calls):
                if not isinstance(tool_call, dict):
                    continue
                call_id = str(tool_call.get("id") or f"{source_event_id}:tool:{tool_index}")
                payload = dict(record)
                payload["selected_tool_call"] = tool_call
                events.append(
                    AgentEvent(
                        type=EventType.TOOL_CALL.value,
                        actor="assistant",
                        tool_name=str(tool_call.get("name") or "unknown"),
                        tool_call_id=call_id,
                        **{**base, "source_event_id": f"{source_event_id}:tool:{tool_index}", "payload": payload},
                    )
                )
            return events

        if raw_kind in {"tool_use", "tool_call", "toolcall", "function_call"}:
            return [self._tool_event(event, EventType.TOOL_CALL, base, source_event_id)]
        if raw_kind in {"tool_result", "tool_output", "function_call_output"}:
            return [self._tool_event(event, EventType.TOOL_RESULT, base, source_event_id)]
        if raw_kind in {"tool_error", "error"} or event.get("error"):
            return [self._tool_event(event, EventType.TOOL_ERROR, base, source_event_id)]

        role = str(event.get("role") or record.get("role") or raw_kind).lower()
        if role in {"user", "human"} or "user" in raw_kind:
            return [self._message(EventType.USER_MESSAGE.value, "user", event, base)]
        if role in {"assistant", "model", "agent"} or "assistant" in raw_kind or "message" in raw_kind:
            return [self._message(EventType.ASSISTANT_MESSAGE.value, "assistant", event, base)]
        if "usage" in raw_kind and isinstance(event.get("usage"), dict):
            return [AgentEvent(type=EventType.USAGE_RECORDED.value, actor="system", usage=event["usage"], **base)]
        return [AgentEvent(type=EventType.UNKNOWN.value, actor="unknown", **base)]

    def _usage(self, event: dict[str, Any]) -> dict[str, Any] | None:
        usage = event.get("usage") if isinstance(event.get("usage"), dict) else dict(event)
        normalized: dict[str, Any] = {}
        aliases = {
            "input_tokens": ("input_tokens", "inputTokens"),
            "output_tokens": ("output_tokens", "outputTokens"),
            "cached_tokens": ("cached_tokens", "cachedTokens", "cache_read_tokens", "cacheReadTokens"),
            "reasoning_tokens": ("reasoning_tokens", "reasoningTokens"),
            "total_tokens": ("total_tokens", "totalTokens"),
        }
        for target, keys in aliases.items():
            for key in keys:
                if usage.get(key) is not None:
                    normalized[target] = usage[key]
                    break
        return normalized or None

    def _result_event(self, event: dict[str, Any], event_type: EventType, base: dict[str, Any], source_event_id: str) -> AgentEvent:
        enriched = dict(base["payload"])
        enriched["extracted_text"] = _text(event)
        return AgentEvent(
            type=event_type.value,
            actor="tool",
            tool_name=str(event.get("tool_name") or event.get("toolName") or "antigravity"),
            tool_call_id=str(event.get("tool_call_id") or event.get("toolCallId") or source_event_id),
            **{**base, "payload": enriched},
        )

    def _message(self, event_type: str, actor: str, event: dict[str, Any], base: dict[str, Any]) -> AgentEvent:
        enriched = dict(base["payload"])
        enriched["extracted_text"] = _text(event)
        return AgentEvent(type=event_type, actor=actor, **{**base, "payload": enriched})

    def _tool_event(self, event: dict[str, Any], event_type: EventType, base: dict[str, Any], source_event_id: str) -> AgentEvent:
        tool_call = event.get("toolCall") if isinstance(event.get("toolCall"), dict) else event.get("tool_call", {})
        if not isinstance(tool_call, dict):
            tool_call = {}
        name = tool_call.get("name") or event.get("tool_name") or event.get("toolName") or event.get("name") or "unknown"
        call_id = tool_call.get("id") or event.get("tool_call_id") or event.get("toolCallId") or source_event_id
        return AgentEvent(
            **base,
            type=event_type.value,
            actor="tool" if event_type in {EventType.TOOL_RESULT, EventType.TOOL_ERROR} else "assistant",
            tool_name=str(name),
            tool_call_id=str(call_id),
        )
