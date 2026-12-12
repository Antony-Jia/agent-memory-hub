from __future__ import annotations

from pathlib import Path
import re
from typing import Any, Iterable

from adapters.base.jsonl import read_jsonl_increment
from packages.contracts.events import AgentEvent, EventType, parse_timestamp, stable_source_event_id


def _first(mapping: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    return None


def _extract_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(filter(None, (_extract_text(item) for item in value)))
    if isinstance(value, dict):
        for key in ("text", "content", "message", "output", "aggregated_output", "input", "command", "stdout", "stderr", "result", "query"):
            if key in value:
                nested = _extract_text(value.get(key))
                if nested:
                    return nested
        hidden_keys = {"thinking", "reasoning", "chain_of_thought", "thought", "internal_reasoning", "encrypted_content"}
        metadata_keys = {
            "type", "id", "call_id", "tool_call_id", "role", "status", "phase", "timestamp", "created_at",
            "internal_chat_message_metadata_passthrough", "duration", "exit_code", "process_id", "source",
        }
        return "\n".join(
            filter(
                None,
                (
                    _extract_text(item)
                    for key, item in value.items()
                    if str(key).lower() not in hidden_keys and str(key).lower() not in metadata_keys
                ),
            )
        )
    return ""


def _payload(record: dict[str, Any]) -> dict[str, Any]:
    payload = record.get("payload")
    return payload if isinstance(payload, dict) else record


def _item(payload: dict[str, Any]) -> dict[str, Any]:
    current = payload
    for _ in range(4):
        nested = None
        for key in ("item", "msg", "event"):
            value = current.get(key)
            if isinstance(value, dict):
                nested = value
                break
        if nested is None:
            return current
        current = nested
    return current


def _normalize_kind(value: Any) -> str:
    text = str(value or "unknown")
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    return text.replace("-", "_").replace(".", "_").lower()


def _usage_event_usage(payload: dict[str, Any]) -> dict[str, Any]:
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else payload
    normalized = dict(usage)
    if normalized.get("cached_tokens") is None and normalized.get("cached_input_tokens") is not None:
        normalized["cached_tokens"] = normalized.get("cached_input_tokens")
    if normalized.get("reasoning_tokens") is None and normalized.get("reasoning_output_tokens") is not None:
        normalized["reasoning_tokens"] = normalized.get("reasoning_output_tokens")
    return normalized


class CodexRolloutParser:
    parser_version = "4"

    def read_file(self, path: str | Path, offset: int = 0):
        return read_jsonl_increment(path, offset)

    def session_id_for_file(self, path: str | Path, records: Iterable[dict[str, Any]]) -> str:
        for record in records:
            payload = _payload(record)
            meta = payload.get("session_meta") if isinstance(payload.get("session_meta"), dict) else payload
            candidates = [meta]
            for key in ("thread", "read", "goal"):
                nested = meta.get(key)
                if isinstance(nested, dict):
                    candidates.append(nested)
                    if isinstance(nested.get("thread"), dict):
                        candidates.append(nested["thread"])
            for candidate in candidates:
                for key in ("thread_id", "threadId", "session_id", "id", "conversation_id"):
                    if candidate.get(key):
                        return str(candidate[key])
        return Path(path).stem.replace("rollout-", "")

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
        raw_type = str(record.get("type") or "unknown")
        payload = _payload(record)
        inner = _item(payload)
        explicit_event_id = _first(record, "id", "event_id") or _first(payload, "id", "event_id") or _first(inner, "id", "event_id")
        if not explicit_event_id and raw_type == "session_meta":
            explicit_event_id = f"{source_session_id}:session_meta"
        source_event_id = str(explicit_event_id or stable_source_event_id(source_session_id, sequence, record))
        timestamp = parse_timestamp(
            _first(record, "timestamp", "created_at")
            or _first(payload, "timestamp", "created_at")
            or _first(inner, "timestamp", "created_at", "createdAt", "startedAtMs", "completedAtMs", "updatedAt")
        )
        cwd = _first(payload, "cwd", "working_directory") or _first(inner, "cwd", "working_directory") or _first(record, "cwd", "working_directory")
        model = _first(payload, "model", "model_name") or _first(inner, "model", "model_name") or _first(record, "model")
        base = {
            "source": "codex",
            "source_session_id": source_session_id,
            "source_event_id": source_event_id,
            "timestamp": timestamp,
            "model": str(model) if model else None,
            "provider": "openai",
            "cwd": str(cwd) if cwd else None,
            "payload": record,
            "source_ref": source_ref,
        }
        raw_kind = _normalize_kind(inner.get("type") or payload.get("type") or raw_type)
        role = str(inner.get("role") or payload.get("role") or "").lower()

        if raw_type == "session_meta":
            return [AgentEvent(type=EventType.SESSION_START.value, actor="system", **base)]
        if raw_type == "turn_context":
            return [AgentEvent(type=EventType.SESSION_UPDATE.value, actor="system", **base)]
        if raw_kind in {"session_end", "session.end", "thread_end"} or ("session" in raw_kind and "end" in raw_kind):
            return [AgentEvent(type=EventType.SESSION_END.value, actor="system", **base)]
        if "model_change" in raw_kind or "model_changed" in raw_kind:
            return [AgentEvent(type=EventType.MODEL_CHANGE.value, actor="system", **base)]
        if raw_type == "compacted" or "compact" in raw_kind:
            return [AgentEvent(type=EventType.CONTEXT_COMPACT.value, actor="system", **base)]
        if raw_type in {"token_usage_record", "usage"} or raw_kind in {"token_usage", "usage"}:
            usage = _usage_event_usage(payload)
            return [AgentEvent(type=EventType.USAGE_RECORDED.value, actor="system", usage=usage, **base)]
        if raw_kind == "token_count":
            return [AgentEvent(type=EventType.SESSION_UPDATE.value, actor="system", **base)]
        if raw_kind == "reasoning":
            hidden_payload = {"type": "reasoning", "raw_payload": record}
            return [
                AgentEvent(
                    type=EventType.SESSION_UPDATE.value,
                    actor="system",
                    **{**base, "payload": hidden_payload},
                )
            ]
        if raw_kind == "event_msg" and (inner.get("rootTurnId") or inner.get("root_turn_id") or isinstance(inner.get("items"), list)):
            return [AgentEvent(type=EventType.SESSION_UPDATE.value, actor="system", **base)]
        if raw_kind in {"thread_settings_applied", "task_started", "world_state", "additional_tools", "configuration_update"} or raw_type == "world_state":
            return [AgentEvent(type=EventType.SESSION_UPDATE.value, actor="system", **base)]
        if raw_kind == "context_compaction":
            return [AgentEvent(type=EventType.CONTEXT_COMPACT.value, actor="system", **base)]
        if raw_kind == "turn_aborted":
            return [AgentEvent(type=EventType.TASK_FAILED.value, actor="system", **base)]

        if raw_kind in {"user_message", "input_message"} or (role == "user" and "message" in raw_kind):
            return [self._message(EventType.USER_MESSAGE.value, "user", inner, base)]
        if raw_kind in {"agent_message", "assistant_message", "output_message"} or role == "assistant":
            return [self._message(EventType.ASSISTANT_MESSAGE.value, "assistant", inner, base)]

        if raw_kind in {"function_call_output", "custom_tool_call_output", "tool_output", "tool_result", "exec_command_end", "mcp_tool_call_end"}:
            return [self._tool_event(inner, EventType.TOOL_RESULT.value, base, source_event_id)]
        if raw_kind in {"function_call", "tool_call", "custom_tool_call"}:
            return [self._tool_event(inner, EventType.TOOL_CALL.value, base, source_event_id)]
        if raw_kind in {"local_shell_call", "exec_command_begin", "exec_command", "command_execution"}:
            return [self._tool_event(inner, EventType.COMMAND_EXEC.value, base, source_event_id, default_tool="shell")]
        if raw_kind in {"file_change", "patch_apply_begin", "apply_patch", "file_edit"}:
            return [self._tool_event(inner, EventType.FILE_WRITE.value, base, source_event_id, default_tool="file")]
        if raw_kind == "mcp_tool_call":
            call_base = {**base, "source_event_id": f"{source_event_id}:call"}
            result_base = {**base, "source_event_id": f"{source_event_id}:result"}
            return [
                self._tool_event(inner, EventType.MCP_CALL.value, call_base, call_base["source_event_id"], default_tool="mcp"),
                self._tool_event(inner, EventType.TOOL_RESULT.value, result_base, result_base["source_event_id"], default_tool="mcp"),
            ]
        if raw_kind == "image_view":
            return [self._tool_event(inner, EventType.ARTIFACT_CREATED.value, base, source_event_id, default_tool="image")]
        if raw_kind == "extension":
            return [self._tool_event(inner, EventType.TOOL_RESULT.value, base, source_event_id, default_tool="extension")]
        if "mcp" in raw_kind:
            return [self._tool_event(inner, EventType.MCP_CALL.value, base, source_event_id, default_tool="mcp")]
        if "subagent" in raw_kind or "sub_agent" in raw_kind:
            return [self._tool_event(inner, EventType.TOOL_CALL.value, base, source_event_id, default_tool="subagent")]
        if "approval" in raw_kind:
            return [AgentEvent(type=EventType.SESSION_UPDATE.value, actor="user", **base)]
        if "turn_failed" in raw_kind or raw_kind in {"error", "failed"} or "failed" in raw_kind:
            return [AgentEvent(type=EventType.TASK_FAILED.value, actor="system", **base)]
        if "turn_complete" in raw_kind or "task_complete" in raw_kind:
            return [AgentEvent(type=EventType.TASK_COMPLETE.value, actor="system", **base)]
        if "thread_fork" in raw_kind or "fork" in raw_kind:
            return [AgentEvent(type=EventType.SESSION_UPDATE.value, actor="system", **base)]

        # Generic response_item fallback: classify common nested item shapes while
        # preserving the full unknown record in payload for parser upgrades.
        if raw_type == "response_item":
            if role == "user":
                return [self._message(EventType.USER_MESSAGE.value, "user", inner, base)]
            return [self._message(EventType.ASSISTANT_MESSAGE.value, "assistant", inner, base)]
        return [AgentEvent(type=EventType.UNKNOWN.value, actor="unknown", **base)]

    def _message(self, event_type: str, actor: str, inner: dict[str, Any], base: dict[str, Any]) -> AgentEvent:
        enriched = dict(base["payload"])
        enriched["extracted_text"] = _extract_text(inner)
        return AgentEvent(type=event_type, actor=actor, **{**base, "payload": enriched})

    def _tool_event(
        self, inner: dict[str, Any], event_type: str, base: dict[str, Any], source_event_id: str, default_tool: str = "unknown"
    ) -> AgentEvent:
        name = inner.get("name") or inner.get("tool_name") or inner.get("tool") or default_tool
        call_id = inner.get("call_id") or inner.get("tool_call_id") or inner.get("id") or source_event_id
        enriched = dict(base["payload"])
        extracted = _extract_text(inner)
        if isinstance(inner.get("command"), str) and inner.get("command") not in extracted:
            output = _extract_text(inner.get("aggregated_output") or inner.get("output") or "")
            extracted = "\n".join(filter(None, [inner["command"], output or extracted]))
        if extracted:
            enriched["extracted_text"] = extracted
        return AgentEvent(
            **{**base, "payload": enriched},
            type=event_type,
            actor="tool" if event_type in {EventType.TOOL_RESULT.value, EventType.TOOL_ERROR.value} else "assistant",
            tool_name=str(name),
            tool_call_id=str(call_id),
        )
