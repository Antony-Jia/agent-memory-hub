from __future__ import annotations

import hashlib
import json
import re
from typing import Any

TEXT_TYPES = {
    "user.message",
    "assistant.message",
    "tool.call",
    "tool.result",
    "tool.error",
    "command.exec",
    "file.write",
    "file.read",
    "mcp.call",
}

TOOL_STATUS_TYPES = {"tool.call", "tool.result", "tool.error", "command.exec", "mcp.call"}
FAILURE_MARKERS = ("failed", "error", "exception", "traceback", "missing", "denied", "not found", "失败", "报错", "缺少", "无法", "错误")
SUCCESS_MARKERS = ("passed", "succeeded", "success", "ok", "returned", "通过", "成功", "返回结果", "完成")


def compact_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def safe_tool_status_text(event: dict[str, Any]) -> str:
    """Synthesize a safe status summary for textless tool/command events.

    Ensures tool failures, non-zero exit codes, or error statuses are never
    silently dropped just because ``content_text`` is empty.
    """
    event_type = str(event.get("event_type") or "")
    if event_type not in TOOL_STATUS_TYPES:
        return ""
    payload = event.get("payload")
    if not isinstance(payload, dict):
        raw_payload = event.get("payload_json")
        if isinstance(raw_payload, str):
            try:
                payload = json.loads(raw_payload)
            except (TypeError, ValueError):
                payload = {}
        else:
            payload = {}
    tool_name = event.get("tool_name") or payload.get("tool_name") or payload.get("name") or payload.get("tool")
    cmd = payload.get("command") or payload.get("cmd")
    exit_code = payload.get("exit_code")
    if exit_code is None:
        exit_code = payload.get("returncode")
    if exit_code is None:
        exit_code = payload.get("exitCode")
    status = payload.get("status")
    ok = payload.get("ok")
    error = payload.get("error") or payload.get("error_message") or payload.get("stderr")
    parts: list[str] = []
    if tool_name:
        parts.append(f"tool={tool_name}")
    if isinstance(cmd, str) and cmd.strip():
        parts.append(f"cmd={compact_text(cmd)[:160]}")
    if exit_code is not None:
        parts.append(f"exit_code={exit_code}")
    if status is not None and str(status).strip():
        parts.append(f"status={status}")
    if ok is not None:
        parts.append(f"ok={ok}")
    if error is not None and str(error).strip():
        parts.append(f"error={compact_text(str(error))[:240]}")
    if not parts and event_type == "tool.error":
        parts.append("status=tool.error")
    return " ".join(parts)


def _event_payload(event: dict[str, Any]) -> dict[str, Any]:
    payload = event.get("payload")
    if isinstance(payload, dict):
        return payload
    raw = event.get("payload_json")
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except (TypeError, ValueError):
            pass
    return {}


def _extract_exit_code(payload: dict[str, Any], text: str) -> int | None:
    for key in ("exit_code", "returncode", "exitCode"):
        val = payload.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
    m = re.search(r"exit[_\s-]?code[=:\s]+(-?\d+)", text, re.IGNORECASE)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def _classify_outcome(event: dict[str, Any], text: str, payload: dict[str, Any]) -> str:
    event_type = str(event.get("event_type") or "")
    if event_type == "tool.call":
        return "unknown"
    exit_code = _extract_exit_code(payload, text)
    if event_type == "tool.error" or (exit_code is not None and exit_code != 0):
        return "failed"
    if payload.get("ok") is False or str(payload.get("status") or "").lower() in {"error", "failed", "failure"}:
        return "failed"
    if str(payload.get("status") or "").lower() in {"partial", "degraded"}:
        return "partial"
    lowered = text.lower()
    if any(marker in lowered or marker in text for marker in FAILURE_MARKERS):
        if any(marker in lowered or marker in text for marker in SUCCESS_MARKERS):
            return "partial"
        return "failed"
    if exit_code == 0 or payload.get("ok") is True or str(payload.get("status") or "").lower() in {"ok", "success", "succeeded"}:
        return "succeeded"
    if event_type == "tool.result":
        return "succeeded" if text.strip() else "unknown"
    return "unknown"


def _extract_explicit_cause(observed: str) -> str | None:
    """Extract an explicitly observed failure cause without guessing."""
    lowered = observed.lower()
    patterns = (
        ("缺少表", "缺少数据表"),
        ("missing table", "缺少数据表"),
        ("no such table", "缺少数据表"),
        ("permission denied", "权限不足"),
        ("command not found", "命令不存在"),
        ("connection refused", "连接被拒绝"),
        ("module not found", "缺少依赖模块"),
        ("modulenotfounderror", "缺少依赖模块"),
    )
    for needle, label in patterns:
        if needle in lowered or needle in observed:
            return label
    return None


def pair_attempts(
    events: list[dict[str, Any]],
    *,
    evidence_ref_by_event: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Pair tool/command calls with their observed results across chunks.

    Pairing uses ``(session_id, tool_call_id)`` and ``(session_id, parent_event_id)``
    only; it never cross-pairs across different sessions and never asserts
    causality solely from timestamp proximity. Partial excerpts never read raw
    un-selected payloads. Repeated failures under the same
    ``(session_id, action, condition, observed)`` are merged with combined
    count and evidence, while different conditions remain separate.
    """
    ref_map = evidence_ref_by_event or {}

    def ref_for(ev_id: str) -> str:
        return ref_map.get(ev_id, ev_id)

    ordered = sorted(
        events,
        key=lambda e: (str(e.get("timestamp") or ""), int(e.get("sequence_no") or 0), str(e.get("id") or "")),
    )

    calls_by_call_id: dict[tuple[str, str], dict[str, Any]] = {}
    calls_by_event_id: dict[tuple[str, str], dict[str, Any]] = {}
    matched_call_keys: set[tuple[str, str]] = set()
    raw_attempts: list[dict[str, Any]] = []

    for event in ordered:
        ev_id = str(event.get("id") or "")
        sess_id = str(event.get("session_id") or "")
        ev_type = str(event.get("event_type") or "")
        is_partial = bool(event.get("_partial"))
        payload = {} if is_partial else _event_payload(event)
        text = str(event.get("content_text") or "").strip()
        if not text and not is_partial:
            text = safe_tool_status_text(event)
        call_id = None if is_partial else (event.get("tool_call_id") or payload.get("tool_call_id") or payload.get("call_id"))
        parent_id = None if is_partial else event.get("parent_event_id")

        if ev_type == "tool.call" and not is_partial:
            action = str(
                payload.get("command")
                or payload.get("cmd")
                or event.get("tool_name")
                or payload.get("tool_name")
                or compact_text(text)[:120]
                or "tool.call"
            )
            entry = {
                "event": event,
                "session_id": sess_id,
                "command": payload.get("command") or payload.get("cmd"),
                "action": action,
                "condition": str(payload.get("condition") or payload.get("env") or "").strip() or None,
                "text": text,
                "call_id": str(call_id) if call_id else None,
            }
            if call_id:
                calls_by_call_id[(sess_id, str(call_id))] = entry
            if ev_id:
                calls_by_event_id[(sess_id, ev_id)] = entry
            continue

        if ev_type in {"tool.result", "tool.error", "command.exec", "mcp.call"}:
            if is_partial:
                # For partial excerpts, only record the cropped text observation without fabricating a hidden command.
                if not text:
                    continue
                outcome = _classify_outcome(event, text, {})
                observed = compact_text(text)[:300]
                raw_attempts.append(
                    {
                        "action": "选段观察",
                        "condition": None,
                        "outcome": outcome,
                        "observed": observed,
                        "cause": _extract_explicit_cause(observed) if outcome in {"failed", "partial"} else None,
                        "recovery": None,
                        "verification": None,
                        "avoid_if": None,
                        "count": 1,
                        "evidence": {
                            "observed": [ref_for(ev_id)] if ev_id else [],
                            "recovery": [],
                            "verification": [],
                        },
                        "_event_id": ev_id,
                        "_session_id": sess_id,
                    }
                )
                continue

            paired_call = None
            if call_id and (sess_id, str(call_id)) in calls_by_call_id:
                paired_call = calls_by_call_id[(sess_id, str(call_id))]
            elif parent_id and (sess_id, str(parent_id)) in calls_by_event_id:
                paired_call = calls_by_event_id[(sess_id, str(parent_id))]

            if paired_call is not None:
                matched_call_keys.add((sess_id, str(paired_call["event"].get("id") or "")))
                action = paired_call["action"]
                condition = paired_call["condition"] or (str(payload.get("condition") or payload.get("env") or "").strip() or None)
            else:
                action = str(
                    payload.get("command")
                    or payload.get("cmd")
                    or event.get("tool_name")
                    or payload.get("tool_name")
                    or compact_text(text)[:120]
                    or ev_type
                )
                condition = str(payload.get("condition") or payload.get("env") or "").strip() or None

            outcome = _classify_outcome(event, text, payload)
            observed = compact_text(text)[:300] if text else f"{ev_type} (no output)"
            exit_code = _extract_exit_code(payload, text)
            if exit_code is not None and f"exit_code={exit_code}" not in observed:
                observed = f"{observed} (exit_code={exit_code})"
            ev_refs = []
            if paired_call and paired_call["event"].get("id"):
                ev_refs.append(ref_for(str(paired_call["event"]["id"])))
            if ev_id:
                r = ref_for(ev_id)
                if r not in ev_refs:
                    ev_refs.append(r)

            avoid_if = None
            cause = None
            if outcome in {"failed", "partial"}:
                cause = _extract_explicit_cause(observed)
                avoid_if = f"避免在未排除「{cause or observed[:80]}」前重复执行 {action[:60]}"

            raw_attempts.append(
                {
                    "action": action,
                    "condition": condition,
                    "outcome": outcome,
                    "observed": observed,
                    "cause": cause,
                    "recovery": None,
                    "verification": None,
                    "avoid_if": avoid_if,
                    "count": 1,
                    "evidence": {
                        "observed": ev_refs,
                        "recovery": [],
                        "verification": [],
                    },
                    "_event_id": ev_id,
                    "_session_id": sess_id,
                    "_command": (paired_call or {}).get("command") or payload.get("command") or payload.get("cmd"),
                    "_confirmed_success": exit_code == 0 or payload.get("ok") is True
                    or str(payload.get("status", "")).lower() in {"ok", "success", "succeeded"},
                }
            )

    # Unmatched tool.call events have unknown outcome (issuing a command != success)
    for (sess_id, ev_id), call_entry in calls_by_event_id.items():
        if (sess_id, ev_id) in matched_call_keys:
            continue
        raw_attempts.append(
            {
                "action": call_entry["action"],
                "condition": call_entry["condition"],
                "outcome": "unknown",
                "observed": compact_text(call_entry["text"])[:200] or "命令已发出，未观察到执行结果",
                "cause": None,
                "recovery": None,
                "verification": None,
                "avoid_if": None,
                "count": 1,
                "evidence": {
                    "observed": [ref_for(ev_id)] if ev_id else [],
                    "recovery": [],
                    "verification": [],
                },
                "_event_id": ev_id,
                "_session_id": sess_id,
            }
        )

    # Only an explicit successful retry of the same command under the same
    # conditions closes a failure. A later failure starts a new episode.
    merged: list[dict[str, Any]] = []
    pending: dict[tuple[str, str, str | None], tuple[int, dict[str, Any]]] = {}
    migrations: dict[tuple[str, str | None], tuple[int, dict[str, Any]]] = {}
    for idx, attempt in enumerate(raw_attempts):
        session = attempt["_session_id"]
        condition = attempt["condition"]
        command = str(attempt.get("_command") or "").strip()
        key = (session, command, condition)
        prior = pending.get(key) if command and session else None
        previous = prior[1] if prior else None
        clean = {k: v for k, v in attempt.items() if not k.startswith("_")}
        if attempt["outcome"] in {"failed", "partial"}:
            clean["recovery_status"] = "unresolved" if command and session else "unknown"
            if previous:
                clean["recovery_status"] = "failed_again"
                if previous["observed"] == clean["observed"] and previous["outcome"] == clean["outcome"]:
                    previous["count"] += 1
                    previous["recovery_status"] = "failed_again"
                    refs = previous["evidence"]["observed"]
                    refs.extend(ref for ref in clean["evidence"]["observed"] if ref not in refs)
                    pending[key] = (idx, previous)
                    continue
            if command and session:
                pending[key] = (idx, clean)
        elif attempt["outcome"] == "succeeded" and attempt.get("_confirmed_success") and command:
            if previous:
                failed_at, _ = pending.pop(key)
                previous["verification"] = clean["observed"]
                previous["evidence"]["verification"] = list(clean["evidence"]["observed"])
                previous["recovery_status"] = "verified_retry"
                previous["avoid_if"] = None
                # Record a relevant change as a possibility, never a proven cause.
                change = migrations.get((session, condition))
                if previous["cause"] == "缺少数据表" and change and change[0] > failed_at:
                    candidate = change[1]
                    previous["recovery"] = f"可能相关：{candidate['action']} → {candidate['observed']}"[:240]
                    previous["evidence"]["recovery"] = list(candidate["evidence"]["observed"])
            if re.search(r"\b(?:migrate|migrations?)\b|数据库迁移", command, re.I):
                migrations[(session, condition)] = (idx, clean)
        merged.append(clean)
    return merged


def split_event_text(text: str, max_chars: int) -> list[tuple[int, int, str]]:
    if len(text) <= max_chars:
        return [(0, len(text), text)] if text else []
    parts: list[tuple[int, int, str]] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chars)
        if end < len(text):
            boundary = max(text.rfind("\n", start, end), text.rfind("。", start, end), text.rfind(" ", start, end))
            if boundary > start + max_chars // 2:
                end = boundary + 1
        parts.append((start, end, text[start:end]))
        start = end
    return parts


def segment_events(events: list[dict[str, Any]], max_chars: int = 4000) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    original_count = len(events)
    filtered_count = 0
    chunk_count = 0
    processed_event_ids: set[str] = set()
    # Cross-chunk call pairing index: maps tool_call_id / event_id -> summary so
    # downstream chunks retain necessary pairing context without full replay.
    call_index: dict[str, dict[str, Any]] = {}

    def flush() -> None:
        nonlocal current
        if current and current["events"]:
            current["text"] = "\n".join(current["lines"])
            current["fingerprint_material"] = [
                {
                    "event_id": item["event"]["id"],
                    "start": item["start"],
                    "end": item["end"],
                    "hash": hashlib.sha256(item["text"].encode("utf-8")).hexdigest(),
                    "branch": item["event"].get("parent_event_id"),
                }
                for item in current["events"]
            ]
            current.pop("lines")
            segments.append(current)
        current = None

    for event in events:
        ev_type = str(event.get("event_type") or "")
        text = str(event.get("content_text") or "")
        synthesized_status = False
        if not text.strip():
            status_text = safe_tool_status_text(event)
            if status_text:
                text = status_text
                synthesized_status = True
        if not text.strip() or ev_type not in TEXT_TYPES:
            filtered_count += 1
            continue
        if ev_type == "tool.call":
            call_id = event.get("tool_call_id")
            if call_id:
                call_index[str(call_id)] = {
                    "event_id": event.get("id"),
                    "tool_name": event.get("tool_name"),
                    "summary": compact_text(text)[:120],
                }
        parts = split_event_text(text, max_chars)
        for part_index, (start, end, chunk) in enumerate(parts):
            link_hint = ""
            if ev_type in {"tool.result", "tool.error"} and event.get("tool_call_id"):
                prior = call_index.get(str(event.get("tool_call_id")))
                if prior and prior.get("summary"):
                    link_hint = f" (call={prior['summary']})"
            rendered = f"{event.get('timestamp')} [{ev_type}/{event.get('actor')}]{link_hint} {compact_text(chunk)}"
            should_start = current is None
            if current is not None:
                current_chars = sum(len(line) + 1 for line in current["lines"])
                would_exceed = current_chars + len(rendered) + 1 > max_chars
                user_boundary = ev_type == "user.message" and current_chars > max_chars // 2
                should_start = would_exceed or user_boundary or len(parts) > 1
            if should_start:
                flush()
                current = {"index": len(segments), "events": [], "lines": [], "text": ""}
            assert current is not None
            current["events"].append({
                "event": event,
                "start": start,
                "end": end,
                "part": part_index,
                "text": chunk,
                "synthesized_status": synthesized_status,
            })
            current["lines"].append(rendered)
            processed_event_ids.add(str(event.get("id")))
            chunk_count += 1
    flush()
    coverage = {
        "original_events": original_count,
        "processed_events": len(processed_event_ids),
        "filtered_events": filtered_count,
        "failed_ranges": [],
        "segments": len(segments),
        "chunks": chunk_count,
        "deduplicated_events": 0,
        "complete": filtered_count + len(processed_event_ids) >= original_count,
    }
    return segments, coverage


def batch_fingerprint(
    segment: dict[str, Any],
    *,
    model: str = "local-rules",
    prompt_version: str = "rules-v1",
    scope: dict[str, Any] | None = None,
) -> str:
    material = {
        "items": segment.get("fingerprint_material") or [],
        "model": model,
        "prompt_version": prompt_version,
        "protocol_version": 2,
        "scope": scope or {},
    }
    return hashlib.sha256(json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
