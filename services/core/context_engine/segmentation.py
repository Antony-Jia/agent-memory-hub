from __future__ import annotations

import hashlib
import json
import re
from typing import Any

TEXT_TYPES = {"user.message", "assistant.message", "tool.call", "tool.result", "tool.error", "command.exec", "file.write", "file.read", "mcp.call"}


def compact_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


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
        text = str(event.get("content_text") or "")
        if not text.strip() or event.get("event_type") not in TEXT_TYPES:
            filtered_count += 1
            continue
        parts = split_event_text(text, max_chars)
        for part_index, (start, end, chunk) in enumerate(parts):
            rendered = f"{event.get('timestamp')} [{event.get('event_type')}/{event.get('actor')}] {compact_text(chunk)}"
            should_start = current is None
            if current is not None:
                current_chars = sum(len(line) + 1 for line in current["lines"])
                would_exceed = current_chars + len(rendered) + 1 > max_chars
                user_boundary = event.get("event_type") == "user.message" and current_chars > max_chars // 2
                should_start = would_exceed or user_boundary or len(parts) > 1
            if should_start:
                flush()
                current = {"index": len(segments), "events": [], "lines": [], "text": ""}
            assert current is not None
            current["events"].append({"event": event, "start": start, "end": end, "part": part_index, "text": chunk})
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
