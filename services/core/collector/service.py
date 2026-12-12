from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from adapters.antigravity.adapter import AntigravityAdapter
from adapters.antigravity.hook_receiver import default_spool_dir
from adapters.base.jsonl import file_identity
from adapters.codex.adapter import CodexAdapter
from adapters.codex.app_server import export_app_server_snapshot
from adapters.pi.adapter import PiAdapter
from packages.contracts.events import text_from_payload
from packages.contracts.sessions import AgentSource, SessionInfo
from services.core.database.store import SQLiteStore
from services.core.intelligence.branches import build_branch_tree
from services.core.intelligence.projects import identify_project

EXPLICIT_TASK_PATTERN = re.compile(r"(?:amh[-_ ]?task|task[-_ ]?id)\s*[:=]\s*([0-9a-fA-F-]{8,64})")
PARENT_SESSION_KEYS = {"parentSessionId", "parent_session_id", "parentThreadId", "parent_thread_id", "forked_from", "forkedFrom"}
SUBAGENT_SESSION_KEYS = {"subagentId", "subagent_id", "subagentThreadId", "subagent_thread_id", "childThreadId", "child_thread_id"}
logger = logging.getLogger(__name__)


def _deep_find(value: Any, keys: set[str]) -> Any:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in keys and item not in (None, ""):
                return item
        for item in value.values():
            found = _deep_find(item, keys)
            if found not in (None, ""):
                return found
    elif isinstance(value, list):
        for item in value:
            found = _deep_find(item, keys)
            if found not in (None, ""):
                return found
    return None


def _deep_find_all(value: Any, keys: set[str]) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key in keys and item not in (None, ""):
                found.append(str(item))
            else:
                found.extend(_deep_find_all(item, keys))
    elif isinstance(value, list):
        for item in value:
            found.extend(_deep_find_all(item, keys))
    return list(dict.fromkeys(found))


def _dedupe_near_duplicate_events(events: list[Any]) -> list[Any]:
    output: list[Any] = []
    last_seen: dict[tuple[Any, ...], tuple[int, datetime, str | None]] = {}
    for event in events:
        content = text_from_payload(event.payload).strip()
        sequence = int(event.sequence_no or 0)
        key = (event.type, event.actor, event.tool_name, content)
        raw = event.payload.get("raw") if isinstance(event.payload.get("raw"), dict) else {}
        raw_type = str(raw.get("type")) if raw.get("type") else None
        previous = last_seen.get(key)
        if content and previous:
            previous_sequence, previous_timestamp, previous_raw_type = previous
            seconds = abs((event.timestamp - previous_timestamp).total_seconds())
            wrapper_pair = {raw_type, previous_raw_type} == {"response_item", "event_msg"}
            if event.source == "codex" and wrapper_pair and sequence - previous_sequence <= 3 and seconds <= 5:
                continue
        output.append(event)
        if content:
            last_seen[key] = (sequence, event.timestamp, raw_type)
    return output


def _meaningful_user_title(events: list[Any]) -> str | None:
    for event in events:
        if event.type != "user.message":
            continue
        text = text_from_payload(event.payload).strip()
        lowered = text.lower()
        if not text:
            continue
        if (
            lowered.startswith("# agents.md instructions")
            or lowered.startswith("<instructions>")
            or lowered.startswith("<environment_context")
            or lowered.startswith("<turn_aborted>")
            or lowered.startswith("the following is the codex agent history whose request action")
        ):
            continue
        text = re.sub(r"^<user_request>\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*</user_request>$", "", text, flags=re.IGNORECASE).strip()
        return text[:120] or None
    return None


def adapter_registry() -> dict[str, Any]:
    registry: dict[str, Any] = {
        "pi": PiAdapter(),
        "codex": CodexAdapter(),
        "antigravity": AntigravityAdapter(),
    }
    try:
        plugins = entry_points(group="agent_memory_hub.adapters")
    except TypeError:
        plugins = entry_points().get("agent_memory_hub.adapters", [])
    for plugin in plugins:
        try:
            adapter_type = plugin.load()
            adapter = adapter_type()
            if getattr(adapter, "provider", None):
                registry[adapter.provider] = adapter
        except Exception:
            logger.exception("failed to load adapter plugin: %s", getattr(plugin, "name", plugin))
            continue
    return registry


class CollectorService:
    def __init__(self, store: SQLiteStore):
        self.store = store
        self.adapters = adapter_registry()

    def discover_sources(self) -> list[dict[str, Any]]:
        discovered: list[dict[str, Any]] = []
        for adapter in self.adapters.values():
            for source in adapter.detect():
                source_id = self.store.upsert_source(source)
                row = self.store.get_source(source_id)
                if row:
                    discovered.append(row)
        spool_dir = default_spool_dir()
        try:
            spool_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        source = AgentSource(
            provider="antigravity",
            surface="hooks",
            display_name="Antigravity Hook Spool",
            root_path=str(spool_dir),
            status="discovered",
        )
        source_id = self.store.upsert_source(source)
        row = self.store.get_source(source_id)
        if row:
            discovered.append(row)
        return discovered

    def sync_all(self) -> dict[str, Any]:
        sources = self.discover_sources()
        results = [self.sync_source(source["id"]) for source in sources]
        return {
            "sources": len(results),
            "files": sum(item["files"] for item in results),
            "inserted": sum(item["inserted"] for item in results),
            "duplicates": sum(item["duplicates"] for item in results),
            "errors": sum(item["errors"] for item in results),
            "results": results,
        }

    def sync_source(self, source_id: str) -> dict[str, Any]:
        source = self.store.get_source(source_id)
        if not source:
            raise KeyError(f"source not found: {source_id}")
        if not source.get("enabled", 1):
            return {"source_id": source_id, "files": 0, "inserted": 0, "duplicates": 0, "errors": 0, "disabled": True}
        adapter = self.adapters.get(source["provider"])
        if not adapter:
            raise ValueError(f"no adapter for provider: {source['provider']}")
        root = source.get("root_path")
        totals = {"source_id": source_id, "files": 0, "inserted": 0, "duplicates": 0, "errors": 0}
        if source["provider"] == "codex" and source.get("surface") == "app-server" and root:
            totals["errors"] += self._refresh_codex_app_server(Path(root), source["id"])
        files = adapter.iter_session_files(root) if root else []
        for path in files:
            result = self.sync_file(adapter, source, path)
            totals["files"] += 1
            totals["inserted"] += result["inserted"]
            totals["duplicates"] += result["duplicates"]
            totals["errors"] += result["errors"]
        self.relink_missing_parent_sessions()
        self.store.mark_source_synced(source_id, "ok" if totals["errors"] == 0 else "degraded")
        return totals

    def sync_transcript_for_session(self, session_id: str) -> dict[str, int]:
        session = self.store.get_session(session_id)
        if not session:
            raise KeyError(f"session not found: {session_id}")
        transcript = (session.get("source_metadata") or {}).get("transcript_path")
        if not transcript:
            raise ValueError("session has no transcript_path")
        path = Path(transcript).expanduser()
        if not path.exists():
            raise FileNotFoundError(path)
        source = self.store.get_source(session["source_id"])
        if not source:
            raise KeyError(f"source not found: {session['source_id']}")
        adapter = self.adapters[source["provider"]]
        return self.sync_file(adapter, source, path, expected_session_id=session["source_session_id"])

    def _refresh_codex_app_server(self, root: Path, source_id: str) -> int:
        if os.environ.get("AMH_DISABLE_CODEX_APP_SERVER", "").lower() in {"1", "true", "yes"}:
            return 0
        marker = root / ".last-app-server-export"
        try:
            if marker.exists() and time.time() - marker.stat().st_mtime < 55:
                return 0
            root.mkdir(parents=True, exist_ok=True)
            export_app_server_snapshot(root)
            marker.write_text(str(time.time()), encoding="utf-8")
            try:
                marker.chmod(0o600)
            except OSError:
                pass
            return 0
        except Exception as exc:
            self.store.record_parse_error(str(root), 0, f"codex app-server export failed: {exc}", "", source_id)
            try:
                marker.write_text(str(time.time()), encoding="utf-8")
            except OSError:
                pass
            return 1

    def _find_session_by_provider_source_id(self, provider: str, source_session_id: str) -> dict[str, Any] | None:
        for source in self.store.list_sources():
            if source.get("provider") != provider:
                continue
            row = self.store.get_session_by_source_session_id(source["id"], source_session_id)
            if row:
                return row
        return None

    def relink_missing_parent_sessions(self) -> int:
        linked = 0
        for session in self.store.list_sessions(limit=10000):
            if session.get("parent_session_id"):
                continue
            parent_source_id = (session.get("source_metadata") or {}).get("parent_source_session_id")
            if not parent_source_id:
                continue
            parent = self._find_session_by_provider_source_id(session.get("provider") or "", str(parent_source_id))
            if parent and parent["id"] != session["id"]:
                self.store.set_session_parent(session["id"], parent["id"])
                linked += 1
        return linked

    def _register_transcript_source(self, transcript_path: str, provider: str) -> str | None:
        transcript = Path(transcript_path).expanduser()
        try:
            resolved_transcript = transcript.resolve(strict=False)
        except OSError:
            resolved_transcript = transcript.absolute()
        for source in self.store.list_sources():
            if source.get("provider") != provider or not source.get("root_path"):
                continue
            try:
                resolved_root = Path(source["root_path"]).expanduser().resolve(strict=False)
                if resolved_transcript.is_relative_to(resolved_root):
                    return source["id"]
            except (OSError, ValueError):
                continue
        parent = transcript.parent
        source = AgentSource(
            provider=provider,
            surface="transcript",
            display_name=f"{provider.title()} Transcript",
            root_path=str(parent),
            status="discovered",
        )
        return self.store.upsert_source(source)

    def _index_artifact_directory(self, session_id: str, root: Path, *, max_files: int = 500) -> int:
        if not root.exists() or not root.is_dir():
            return 0
        indexed = 0
        for path in sorted(root.rglob("*")):
            if indexed >= max_files:
                break
            try:
                if not path.is_file() or path.is_symlink():
                    continue
                stat = path.stat()
                digest = None
                if stat.st_size <= 5 * 1024 * 1024:
                    digest = hashlib.sha256(path.read_bytes()).hexdigest()
                self.store.ensure_artifact(
                    session_id=session_id,
                    path=str(path),
                    name=path.name,
                    file_type=path.suffix.lstrip(".") or None,
                    operation="artifact.created",
                    size=stat.st_size,
                    sha256=digest,
                )
                indexed += 1
            except OSError:
                continue
        return indexed

    def sync_file(
        self,
        adapter: Any,
        source: dict[str, Any],
        path: Path,
        *,
        expected_session_id: str | None = None,
    ) -> dict[str, int]:
        cursor = self.store.get_sync_cursor(source["id"], str(path)) or {}
        immutable_snapshot = source.get("provider") == "codex" and source.get("surface") == "app-server"
        parser_changed = bool(cursor) and cursor.get("parser_version") != str(getattr(adapter, "parser_version", ""))
        offset = 0 if immutable_snapshot or parser_changed else int(cursor.get("byte_offset") or 0)
        line_offset = 0 if immutable_snapshot or parser_changed else int(cursor.get("line_offset") or 0)
        current_identity = file_identity(path)
        file_replaced = bool(cursor.get("file_identity") and cursor.get("file_identity") != current_identity)
        if immutable_snapshot and not parser_changed and cursor.get("file_identity") == current_identity:
            return {"inserted": 0, "duplicates": 0, "errors": 0}
        if file_replaced:
            offset = 0
            line_offset = 0
        parsed = adapter.parser.read_file(path, offset)
        if parsed.truncated:
            line_offset = 0
        errors = 0
        for line_no, error, excerpt in parsed.errors:
            self.store.record_parse_error(str(path), line_offset + line_no, error, excerpt, source["id"])
            errors += 1
        inserted = duplicates = 0
        if parsed.records:
            existing_session = self.store.get_session_by_source_path(source["id"], str(path))
            session_id_raw, events = adapter.parser.normalize_file(
                parsed.records,
                path=path,
                start_sequence=line_offset,
                source_session_id=expected_session_id or (None if file_replaced else (existing_session or {}).get("source_session_id")),
                line_numbers=parsed.line_numbers,
            )
            records_by_sequence = {}
            for record_index, record in enumerate(parsed.records):
                line_number = parsed.line_numbers[record_index] if record_index < len(parsed.line_numbers) else record_index + 1
                records_by_sequence[line_offset + line_number - 1] = record
            for event in events:
                if event.sequence_no is None:
                    continue
                raw_record = records_by_sequence.get(event.sequence_no)
                if raw_record is not None:
                    event.payload.setdefault("raw", raw_record)
            events = _dedupe_near_duplicate_events(events)
            first_user = next((event for event in events if event.type == "user.message"), None)
            title = _meaningful_user_title(events)
            cwd = None
            if first_user:
                cwd = first_user.cwd
            cwd = cwd or next((event.cwd for event in events if event.cwd), None)
            project_id = None
            project = identify_project(cwd)
            if project and project.get("canonical_root"):
                project_id = self.store.upsert_project(
                    project["canonical_root"],
                    name=project.get("name"),
                    git_remote=project.get("git_remote"),
                    git_branch=project.get("git_branch"),
                )
            transcript_path = None
            artifact_directory = None
            parent_source_session_id = None
            subagent_ids: list[str] = []
            for raw in parsed.records:
                hook_event = raw.get("event") if isinstance(raw.get("event"), dict) else raw
                transcript_path = transcript_path or hook_event.get("transcriptPath")
                artifact_directory = artifact_directory or hook_event.get("artifactDirectoryPath")
                parent_source_session_id = parent_source_session_id or _deep_find(raw, PARENT_SESSION_KEYS)
                for subagent_id in _deep_find_all(raw, SUBAGENT_SESSION_KEYS):
                    if subagent_id not in subagent_ids:
                        subagent_ids.append(subagent_id)
            if transcript_path:
                self._register_transcript_source(str(transcript_path), source["provider"])
            parent_session_id = None
            if parent_source_session_id:
                parent = self.store.get_session_by_source_session_id(source["id"], str(parent_source_session_id))
                if not parent:
                    parent = self._find_session_by_provider_source_id(source["provider"], str(parent_source_session_id))
                parent_session_id = parent["id"] if parent else None
            session_key = SessionInfo(
                source_id=source["id"],
                source_session_id=session_id_raw,
                title=title,
                cwd=cwd,
                project_id=project_id,
                parent_session_id=parent_session_id,
                status="active",
                source_path=str(path),
                source_metadata={
                    "adapter": source["provider"],
                    "surface": source.get("surface"),
                    "parser_version": adapter.parser_version,
                    "file_name": path.name,
                    "transcript_path": transcript_path,
                    "artifact_directory": artifact_directory,
                    "parent_source_session_id": str(parent_source_session_id) if parent_source_session_id else None,
                    "subagent_ids": subagent_ids,
                },
            )
            db_session_id = self.store.upsert_session(session_key)
            for event in events:
                if event.type != "user.message":
                    continue
                for explicit_task_id in EXPLICIT_TASK_PATTERN.findall(text_from_payload(event.payload)):
                    if self.store.get_task(explicit_task_id):
                        self.store.link_task_session(explicit_task_id, db_session_id, "explicit", 1.0)
            if artifact_directory:
                self._index_artifact_directory(db_session_id, Path(artifact_directory).expanduser())
            write_result = self.store.insert_events(db_session_id, events)
            inserted = write_result["inserted"]
            duplicates = write_result["duplicates"]
            if inserted:
                rows = self.store.session_events(db_session_id, limit=10000)
                tree = build_branch_tree(rows)
                active = tree.get("active_leaf_id")
                self.store.set_session_active_branch(db_session_id, active)
                event_types = {row.get("event_type") for row in rows}
                if "task.failed" in event_types:
                    self.store.set_session_status(db_session_id, "failed")
                elif "task.complete" in event_types or "session.end" in event_types:
                    self.store.set_session_status(db_session_id, "completed")
                self.store.update_session_time_range(db_session_id)
        last_hash = None
        if parsed.records:
            encoded = json.dumps(parsed.records[-1], ensure_ascii=False, sort_keys=True, default=str)
            last_hash = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        try:
            modified_at = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()
        except OSError:
            modified_at = None
        self.store.save_sync_cursor(
            source["id"],
            str(path),
            parsed.offset,
            file_size=parsed.file_size,
            file_identity=file_identity(path),
            last_line_hash=last_hash,
            line_offset=line_offset + parsed.line_count,
            last_modified_at=modified_at,
            parser_version=str(getattr(adapter, "parser_version", "")),
        )
        return {"inserted": inserted, "duplicates": duplicates, "errors": errors}
