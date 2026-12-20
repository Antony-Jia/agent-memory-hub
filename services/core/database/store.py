from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from packages.contracts.events import AgentEvent, stable_payload_hash, text_from_payload, utcnow
from packages.contracts.handoffs import HandoffRecord
from packages.contracts.sessions import AgentSource, SessionInfo
from packages.contracts.tasks import Task
from services.core.collector.sanitizer import sanitize_value

from .schema import SCHEMA_SQL, SCHEMA_VERSION


def default_data_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / "AgentMemoryHub"


def default_db_path() -> Path:
    return default_data_dir() / "data" / "amh.db"


def resolve_db_path(explicit_path: str | Path | None = None) -> Path:
    """Resolve the database path consistently for API, MCP and scripts.

    Precedence is: explicit caller supplied path, AMH_DB, then the per-user
    application support default. The value is expanded but not required to
    exist yet; SQLiteStore creates the parent directory.
    """
    value = explicit_path or os.environ.get("AMH_DB") or default_db_path()
    return Path(value).expanduser()


def _json(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, sort_keys=True, default=str)


def _rows(cursor: sqlite3.Cursor) -> list[dict[str, Any]]:
    return [dict(row) for row in cursor.fetchall()]


def _fts_query(query: str) -> str:
    terms = [term.strip() for term in query.split() if term.strip()]
    if not terms:
        terms = [query]
    escaped = ['"' + term.replace('"', '""') + '"' for term in terms]
    return " AND ".join(escaped)


def _artifact_path(payload: dict[str, Any]) -> str | None:
    path_keys = {"path", "file", "filename", "file_path", "target_file", "targetPath", "filePath"}
    context_keys = {"cwd", "workdir", "workspace", "working_directory", "project_path", "transcriptPath", "artifactDirectoryPath"}
    context_values: set[str] = set()

    def walk(value: Any) -> str | None:
        if isinstance(value, dict):
            for key in path_keys:
                item = value.get(key)
                if isinstance(item, str) and item.strip():
                    return item.strip()
            for key, item in value.items():
                if key in context_keys and isinstance(item, str):
                    context_values.add(item)
                    continue
                found = walk(item)
                if found:
                    return found
        elif isinstance(value, list):
            for item in value:
                found = walk(item)
                if found:
                    return found
        return None

    direct = walk(payload)
    if direct:
        return direct
    encoded = json.dumps(payload, ensure_ascii=False)
    for match in re.finditer(r"(?:/[^\s\"'`]+|\.?[A-Za-z0-9_./-]+\.(?:py|ts|tsx|js|jsx|md|json|toml|rs|css|html))", encoded):
        candidate = match.group(0).strip('",')
        if candidate and candidate not in context_values:
            return candidate
    return None


def _usage_lookup(usage: dict[str, Any], snake_key: str) -> Any:
    parts = snake_key.split("_")
    camel_key = parts[0] + "".join(part.title() for part in parts[1:])
    candidates: list[dict[str, Any]] = [usage]
    for nested_key in ("usage", "total_token_usage", "totalTokenUsage", "last_token_usage", "lastTokenUsage", "token_usage", "tokenUsage"):
        nested = usage.get(nested_key)
        if isinstance(nested, dict):
            candidates.append(nested)
    for candidate in candidates:
        for key in (snake_key, camel_key):
            if key in candidate and candidate[key] is not None:
                return candidate[key]
    return None


def _int_or_none(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _artifact_operation(event_type: str, tool_name: str | None) -> str | None:
    if event_type in {"file.read", "file.write", "file.delete", "artifact.created"}:
        return event_type
    if event_type not in {"tool.call", "tool.result", "tool.error", "command.exec"} or not tool_name:
        return None
    lowered = tool_name.lower()
    if any(part in lowered for part in ("write", "edit", "patch", "create")):
        return "file.write"
    if "read" in lowered or "open" in lowered:
        return "file.read"
    if "delete" in lowered or "remove" in lowered:
        return "file.delete"
    return None


class SQLiteStore:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout=10000")
        deadline = time.monotonic() + 12
        while True:
            try:
                self.conn.execute("PRAGMA journal_mode=WAL")
                self.conn.execute("PRAGMA foreign_keys=ON")
                self.initialize()
                break
            except sqlite3.OperationalError as exc:
                if "database is locked" not in str(exc).lower() or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

    @contextmanager
    def _write_tx(self) -> Iterator[None]:
        """Join the caller's transaction when one is already open.

        ``with self.conn`` would commit an explicit ``BEGIN IMMEDIATE`` block
        (e.g. commit_handoff_atomic) on exit; participation must be passive.
        """
        if self.conn.in_transaction:
            yield
        else:
            with self.conn:
                yield

    def initialize(self) -> None:
        with self._lock:
            with self.conn:
                self.conn.executescript(SCHEMA_SQL)
                cursor_columns = {
                    row["name"] for row in self.conn.execute("PRAGMA table_info(sync_cursors)").fetchall()
                }
                if "line_offset" not in cursor_columns:
                    self.conn.execute("ALTER TABLE sync_cursors ADD COLUMN line_offset INTEGER NOT NULL DEFAULT 0")
                if "parser_version" not in cursor_columns:
                    self.conn.execute("ALTER TABLE sync_cursors ADD COLUMN parser_version TEXT")
                fts_row = self.conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='table' AND name='events_fts'"
                ).fetchone()
                if fts_row and "trigram" not in str(fts_row["sql"]).lower():
                    self.conn.execute("DROP TABLE events_fts")
                    self.conn.execute(
                        "CREATE VIRTUAL TABLE events_fts USING fts5(event_id UNINDEXED, content_text, tokenize='trigram')"
                    )
                    self.conn.execute(
                        "INSERT INTO events_fts(event_id, content_text) SELECT id, content_text FROM events"
                    )
                version_row = self.conn.execute("SELECT MAX(version) version FROM schema_migrations").fetchone()
                if not version_row or version_row["version"] is None:
                    self.conn.execute("INSERT INTO schema_migrations(version) VALUES (1)")

            current = self.schema_version()
            if current > SCHEMA_VERSION:
                raise RuntimeError(
                    f"database schema version {current} is newer than this application supports ({SCHEMA_VERSION})"
                )
            if current < SCHEMA_VERSION:
                self._backup_before_migration(current)
                self._with_migration_lock(lambda: self._apply_pending_migrations())

    def schema_version(self) -> int:
        # Health probes can arrive on multiple FastAPI worker threads while the
        # connection is otherwise owned by Store methods. Serialize this tiny
        # read as well; concurrent sqlite3 cursors on one connection are not a
        # safe place to save a lock round-trip.
        with self._lock:
            row = self.conn.execute("SELECT MAX(version) version FROM schema_migrations").fetchone()
        return int((row["version"] if row else 0) or 0)

    def _backup_before_migration(self, current_version: int) -> Path:
        backup_path = self.path.with_name(
            f"{self.path.name}.backup-v{current_version}-{time.strftime('%Y%m%d%H%M%S')}"
        )
        target = sqlite3.connect(backup_path)
        try:
            self.conn.backup(target)
            row = target.execute("PRAGMA quick_check").fetchone()
            if not row or row[0] != "ok":
                raise RuntimeError(f"database migration backup failed quick_check: {row[0] if row else 'no result'}")
        finally:
            target.close()
        try:
            backup_path.chmod(0o600)
        except OSError:
            pass
        return backup_path

    def _with_migration_lock(self, operation: Any) -> None:
        lock_path = self.path.with_name(f"{self.path.name}.migrate.lock")
        deadline = time.monotonic() + 10
        fd: int | None = None
        while fd is None:
            try:
                fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode("ascii"))
            except FileExistsError:
                try:
                    pid = int(lock_path.read_text(encoding="ascii").strip() or "0")
                    if pid > 0:
                        os.kill(pid, 0)
                except ProcessLookupError:
                    # A crashed initializer must not make the local database
                    # permanently unavailable. Remove only locks whose recorded
                    # process no longer exists; live owners still win the lock.
                    try:
                        lock_path.unlink()
                    except FileNotFoundError:
                        pass
                    continue
                except (ValueError, OSError):
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("STORE_BUSY: another Agent Memory Hub process is migrating the database")
                time.sleep(0.05)
        try:
            operation()
        finally:
            os.close(fd)
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass

    def _table_count(self, table: str) -> int | None:
        exists = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            return None
        return int(self.conn.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()["c"])

    def _apply_pending_migrations(self) -> None:
        current = self.schema_version()
        if current > SCHEMA_VERSION:
            raise RuntimeError(
                f"database schema version {current} is newer than this application supports ({SCHEMA_VERSION})"
            )
        rebuilt_tables = ("canvases", "canvas_revisions", "canvas_refs", "handoffs", "handoff_inputs", "memory_runs", "memory_batches")
        for version in range(current + 1, SCHEMA_VERSION + 1):
            resource = resources.files("services.core.database.migrations").joinpath(f"{version:03d}_v{version:02d}.sql")
            sql = resource.read_text(encoding="utf-8")
            before_counts = {t: self._table_count(t) for t in rebuilt_tables}
            if self.conn.in_transaction:
                self.conn.commit()
            self.conn.execute("PRAGMA foreign_keys=OFF")
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                for statement in self._sql_statements(sql):
                    try:
                        self.conn.execute(statement)
                    except sqlite3.OperationalError as exc:
                        # SQLite has no ALTER TABLE ... IF NOT EXISTS. Ignoring only
                        # duplicate-column errors keeps interrupted migrations retryable
                        # without hiding real schema corruption.
                        if "duplicate column name" not in str(exc).lower():
                            raise
                for table, before in before_counts.items():
                    if before is not None:
                        after = self._table_count(table)
                        if after != before:
                            raise RuntimeError(f"migration {version} changed row count of {table}: {before} -> {after}")
                fk_issues = self.conn.execute("PRAGMA foreign_key_check").fetchall()
                if fk_issues:
                    raise RuntimeError(f"migration {version} failed foreign_key_check: {len(fk_issues)} violations")
                qc = self.conn.execute("PRAGMA quick_check").fetchone()
                if not qc or qc[0] != "ok":
                    raise RuntimeError(f"migration {version} failed quick_check: {qc[0] if qc else 'no result'}")
                self.conn.execute("INSERT INTO schema_migrations(version) VALUES (?)", (version,))
                self.conn.execute("COMMIT")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise
            finally:
                self.conn.execute("PRAGMA foreign_keys=ON")

    @staticmethod
    def _sql_statements(sql: str) -> list[str]:
        statements: list[str] = []
        for raw in sql.split(";"):
            lines = [line for line in raw.splitlines() if not line.strip().startswith("--")]
            statement = "\n".join(lines).strip()
            if statement:
                statements.append(statement)
        return statements

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def upsert_source(self, source: AgentSource) -> str:
        source_id = source.id or str(uuid.uuid4())
        now = utcnow().isoformat()
        with self._lock, self._write_tx():
            existing = self.conn.execute(
                "SELECT id FROM agent_sources WHERE provider=? AND surface=? AND root_path=?",
                (source.provider, source.surface, source.root_path),
            ).fetchone()
            if existing:
                source_id = existing["id"]
                self.conn.execute(
                    """UPDATE agent_sources SET display_name=?, version=?, last_seen_at=?, updated_at=? WHERE id=?""",
                    (
                        source.display_name,
                        source.version,
                        source.last_seen_at.isoformat(),
                        now,
                        source_id,
                    ),
                )
            else:
                self.conn.execute(
                    """INSERT INTO agent_sources
                    (id,provider,surface,display_name,version,root_path,enabled,last_seen_at,last_sync_at,status)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (
                        source_id,
                        source.provider,
                        source.surface,
                        source.display_name,
                        source.version,
                        source.root_path,
                        int(source.enabled),
                        source.last_seen_at.isoformat(),
                        source.last_sync_at.isoformat() if source.last_sync_at else None,
                        source.status,
                    ),
                )
        return source_id

    def list_sources(self) -> list[dict[str, Any]]:
        with self._lock:
            return _rows(self.conn.execute("SELECT * FROM agent_sources ORDER BY provider, surface"))

    def get_source(self, source_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM agent_sources WHERE id=?", (source_id,)).fetchone()
            return dict(row) if row else None

    def set_source_enabled(self, source_id: str, enabled: bool) -> None:
        with self._lock, self._write_tx():
            self.conn.execute(
                "UPDATE agent_sources SET enabled=?, updated_at=? WHERE id=?",
                (int(enabled), utcnow().isoformat(), source_id),
            )

    def mark_source_synced(self, source_id: str, status: str = "ok") -> None:
        with self._lock, self._write_tx():
            self.conn.execute(
                "UPDATE agent_sources SET last_sync_at=?, status=?, updated_at=? WHERE id=?",
                (utcnow().isoformat(), status, utcnow().isoformat(), source_id),
            )

    def upsert_project(
        self,
        canonical_root: str,
        name: str | None = None,
        git_remote: str | None = None,
        git_branch: str | None = None,
        description: str | None = None,
    ) -> str:
        now = utcnow().isoformat()
        with self._lock, self._write_tx():
            existing = self.conn.execute(
                "SELECT id FROM projects WHERE canonical_root=?", (canonical_root,)
            ).fetchone()
            if existing:
                project_id = existing["id"]
                self.conn.execute(
                    """UPDATE projects SET name=COALESCE(?,name), git_remote=COALESCE(?,git_remote),
                    git_branch=COALESCE(?,git_branch), description=COALESCE(?,description), updated_at=? WHERE id=?""",
                    (name, git_remote, git_branch, description, now, project_id),
                )
                return project_id
            project_id = str(uuid.uuid4())
            self.conn.execute(
                """INSERT INTO projects(id,name,canonical_root,git_remote,git_branch,description)
                   VALUES (?,?,?,?,?,?)""",
                (project_id, name or Path(canonical_root).name, canonical_root, git_remote, git_branch, description),
            )
            return project_id

    def list_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            return _rows(self.conn.execute("SELECT * FROM projects ORDER BY updated_at DESC"))

    def upsert_session(self, session: SessionInfo) -> str:
        now = utcnow().isoformat()
        with self._lock, self._write_tx():
            source_row = self.conn.execute("SELECT provider FROM agent_sources WHERE id=?", (session.source_id,)).fetchone()
            provider = source_row["provider"] if source_row else None
            existing = None
            if provider:
                existing = self.conn.execute(
                    """SELECT sessions.id,sessions.source_metadata,sessions.source_path
                       FROM sessions JOIN agent_sources ON agent_sources.id=sessions.source_id
                       WHERE agent_sources.provider=? AND sessions.source_session_id=?
                       ORDER BY sessions.source_id=? DESC LIMIT 1""",
                    (provider, session.source_session_id, session.source_id),
                ).fetchone()
            if existing is None:
                existing = self.conn.execute(
                    "SELECT id,source_metadata,source_path FROM sessions WHERE source_id=? AND source_session_id=?",
                    (session.source_id, session.source_session_id),
                ).fetchone()
            if existing:
                session_id = existing["id"]
                old_metadata = json.loads(existing["source_metadata"] or "{}")
                new_metadata = {**old_metadata, **{k: v for k, v in session.source_metadata.items() if v is not None}}
                source_paths = set(new_metadata.get("additional_source_paths") or [])
                if existing["source_path"] and existing["source_path"] != session.source_path:
                    source_paths.add(str(existing["source_path"]))
                if session.source_path:
                    source_paths.add(str(session.source_path))
                if source_paths:
                    new_metadata["additional_source_paths"] = sorted(source_paths)
                self.conn.execute(
                    """UPDATE sessions SET title=COALESCE(?,title), cwd=COALESCE(?,cwd),
                    project_id=COALESCE(?,project_id), parent_session_id=COALESCE(?,parent_session_id),
                    status=CASE WHEN ?='active' AND status IN ('completed','failed') THEN status ELSE ? END,
                    active_branch_id=COALESCE(?,active_branch_id), source_path=COALESCE(source_path,?),
                    source_metadata=?, updated_at=? WHERE id=?""",
                    (
                        session.title,
                        session.cwd,
                        session.project_id,
                        session.parent_session_id,
                        session.status,
                        session.status,
                        session.active_branch_id,
                        session.source_path,
                        _json(new_metadata),
                        now,
                        session_id,
                    ),
                )
            else:
                session_id = str(uuid.uuid4())
                self.conn.execute(
                    """INSERT INTO sessions
                    (id,source_id,source_session_id,title,cwd,project_id,parent_session_id,started_at,updated_at,
                     status,active_branch_id,source_path,source_metadata)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        session_id,
                        session.source_id,
                        session.source_session_id,
                        session.title,
                        session.cwd,
                        session.project_id,
                        session.parent_session_id,
                        now,
                        now,
                        session.status,
                        session.active_branch_id,
                        session.source_path,
                        _json(session.source_metadata),
                    ),
                )
        return session_id

    def list_sessions(
        self,
        provider: str | None = None,
        project_id: str | None = None,
        task_id: str | None = None,
        day: str | None = None,
        event_type: str | None = None,
        limit: int | None = 100,
        offset: int = 0,
        project_ids: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        sql = """SELECT sessions.*, agent_sources.provider, agent_sources.surface, agent_sources.display_name AS source_name
                 FROM sessions JOIN agent_sources ON agent_sources.id=sessions.source_id"""
        where: list[str] = []
        params: list[Any] = []
        if task_id:
            sql += " JOIN task_sessions ON task_sessions.session_id=sessions.id AND task_sessions.task_id=?"
            params.append(task_id)
        if provider:
            where.append("agent_sources.provider=?")
            params.append(provider)
        if project_id:
            where.append("sessions.project_id=?")
            params.append(project_id)
        if project_ids is not None:
            if project_ids:
                where.append("sessions.project_id IN (" + ",".join("?" for _ in project_ids) + ")")
                params.extend(project_ids)
            else:
                where.append("1=0")
        if day:
            where.append("substr(sessions.updated_at,1,10)=?")
            params.append(day)
        if event_type:
            where.append("EXISTS (SELECT 1 FROM events WHERE events.session_id=sessions.id AND events.event_type=?)")
            params.append(event_type)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY sessions.updated_at DESC, sessions.id ASC"
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend((limit, offset))
        with self._lock:
            rows = _rows(self.conn.execute(sql, params))
        for row in rows:
            row["source_metadata"] = json.loads(row.get("source_metadata") or "{}")
        return rows

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                """SELECT sessions.*, agent_sources.provider, agent_sources.surface
                   FROM sessions JOIN agent_sources ON agent_sources.id=sessions.source_id WHERE sessions.id=?""",
                (session_id,),
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["source_metadata"] = json.loads(result.get("source_metadata") or "{}")
        return result

    def update_session_time_range(self, session_id: str) -> None:
        with self._lock, self._write_tx():
            row = self.conn.execute(
                "SELECT MIN(timestamp) started_at, MAX(timestamp) updated_at FROM events WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if row and row["started_at"]:
                self.conn.execute(
                    "UPDATE sessions SET started_at=?, updated_at=? WHERE id=?",
                    (row["started_at"], row["updated_at"], session_id),
                )

    def set_session_status(self, session_id: str, status: str) -> None:
        if status not in {"active", "completed", "failed", "unknown"}:
            raise ValueError(f"unsupported session status: {status}")
        with self._lock, self._write_tx():
            self.conn.execute(
                "UPDATE sessions SET status=?, updated_at=? WHERE id=?",
                (status, utcnow().isoformat(), session_id),
            )

    def set_session_parent(self, session_id: str, parent_session_id: str) -> None:
        with self._lock, self._write_tx():
            self.conn.execute(
                "UPDATE sessions SET parent_session_id=?, updated_at=? WHERE id=?",
                (parent_session_id, utcnow().isoformat(), session_id),
            )

    def set_session_active_branch(self, session_id: str, active_branch_id: str | None) -> None:
        with self._lock, self._write_tx():
            self.conn.execute(
                "UPDATE sessions SET active_branch_id=?, updated_at=? WHERE id=?",
                (active_branch_id, utcnow().isoformat(), session_id),
            )

    def get_session_by_source_session_id(self, source_id: str, source_session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM sessions WHERE source_id=? AND source_session_id=? ORDER BY updated_at DESC LIMIT 1",
                (source_id, source_session_id),
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["source_metadata"] = json.loads(result.get("source_metadata") or "{}")
        return result

    def get_session_by_source_path(self, source_id: str, source_path: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM sessions WHERE source_id=? AND source_path=? ORDER BY updated_at DESC LIMIT 1",
                (source_id, source_path),
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["source_metadata"] = json.loads(result.get("source_metadata") or "{}")
        return result

    def insert_events(self, session_id: str, events: Iterable[AgentEvent]) -> dict[str, int]:
        inserted = 0
        duplicates = 0
        usage_inserted = 0
        with self._lock, self._write_tx():
            for sequence, event in enumerate(events):
                safe_payload = sanitize_value(event.payload)
                safe_usage = sanitize_value(event.usage) if event.usage else None
                if event.source_event_id:
                    dedupe_payload = {
                        "source_session_id": event.source_session_id,
                        "source_event_id": event.source_event_id,
                        "type": event.type,
                        "tool_call_id": event.tool_call_id,
                    }
                else:
                    dedupe_payload = {
                        "source_session_id": event.source_session_id,
                        "timestamp": event.timestamp.isoformat(),
                        "type": event.type,
                        "actor": event.actor,
                        "payload": safe_payload,
                        "tool_call_id": event.tool_call_id,
                    }
                payload_hash = stable_payload_hash(dedupe_payload)
                content = sanitize_value(text_from_payload(safe_payload))
                cursor = self.conn.execute(
                    """INSERT OR IGNORE INTO events
                    (id,session_id,source_event_id,sequence_no,timestamp,event_type,actor,parent_event_id,
                     tool_name,tool_call_id,model,provider,payload_json,content_text,source_ref,payload_hash)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        event.id,
                        session_id,
                        event.source_event_id,
                        event.sequence_no if event.sequence_no is not None else sequence,
                        event.timestamp.isoformat(),
                        event.type,
                        event.actor,
                        event.parent_event_id,
                        event.tool_name,
                        event.tool_call_id,
                        event.model,
                        event.provider,
                        _json(safe_payload),
                        content,
                        event.source_ref,
                        payload_hash,
                    ),
                )
                if cursor.rowcount:
                    inserted += 1
                    self.conn.execute(
                        "INSERT INTO events_fts(event_id, content_text) VALUES (?,?)", (event.id, content)
                    )
                    artifact_operation = _artifact_operation(event.type, event.tool_name)
                    if artifact_operation:
                        artifact_path = _artifact_path(safe_payload)
                        if artifact_path:
                            self.conn.execute(
                                """INSERT INTO artifacts(id,session_id,task_id,event_id,name,path,file_type,operation,size,sha256)
                                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                                (
                                    str(uuid.uuid4()),
                                    session_id,
                                    event.task_id,
                                    event.id,
                                    Path(artifact_path).name,
                                    artifact_path,
                                    Path(artifact_path).suffix.lstrip(".") or None,
                                    artifact_operation,
                                    safe_payload.get("size") if isinstance(safe_payload.get("size"), int) else None,
                                    safe_payload.get("sha256") if isinstance(safe_payload.get("sha256"), str) else None,
                                ),
                            )
                    if safe_usage:
                        usage = safe_usage
                        input_tokens = _int_or_none(_usage_lookup(usage, "input_tokens"))
                        output_tokens = _int_or_none(_usage_lookup(usage, "output_tokens"))
                        cached_tokens = _int_or_none(_usage_lookup(usage, "cached_tokens"))
                        reasoning_tokens = _int_or_none(_usage_lookup(usage, "reasoning_tokens"))
                        total = _int_or_none(_usage_lookup(usage, "total_tokens"))
                        if total is None:
                            total = sum(value or 0 for value in (input_tokens, output_tokens))
                            if total == 0 and input_tokens is None and output_tokens is None:
                                total = None
                        usage_cursor = self.conn.execute(
                            """INSERT OR IGNORE INTO usage_records
                            (id,session_id,event_id,provider,model,input_tokens,output_tokens,cached_tokens,
                             reasoning_tokens,total_tokens,estimated_cost,actual_cost,timestamp)
                            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (
                                str(uuid.uuid4()),
                                session_id,
                                event.id,
                                event.provider,
                                event.model,
                                input_tokens,
                                output_tokens,
                                cached_tokens,
                                reasoning_tokens,
                                total,
                                _float_or_none(_usage_lookup(usage, "estimated_cost")),
                                _float_or_none(_usage_lookup(usage, "actual_cost")),
                                event.timestamp.isoformat(),
                            ),
                        )
                        usage_inserted += usage_cursor.rowcount
                else:
                    duplicates += 1
        return {"inserted": inserted, "duplicates": duplicates, "usage_records": usage_inserted}

    def list_events(
        self,
        session_id: str | None = None,
        event_type: str | None = None,
        tool_name: str | None = None,
        provider: str | None = None,
        project_id: str | None = None,
        task_id: str | None = None,
        day: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        sql = """SELECT events.* FROM events
                 JOIN sessions ON sessions.id=events.session_id
                 JOIN agent_sources ON agent_sources.id=sessions.source_id"""
        where: list[str] = []
        params: list[Any] = []
        if task_id:
            sql += " JOIN task_sessions ON task_sessions.session_id=events.session_id AND task_sessions.task_id=?"
            params.append(task_id)
        if session_id:
            where.append("events.session_id=?")
            params.append(session_id)
        if event_type:
            where.append("events.event_type=?")
            params.append(event_type)
        if tool_name:
            where.append("events.tool_name=?")
            params.append(tool_name)
        if provider:
            where.append("agent_sources.provider=?")
            params.append(provider)
        if project_id:
            where.append("sessions.project_id=?")
            params.append(project_id)
        if day:
            where.append("substr(events.timestamp,1,10)=?")
            params.append(day)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY events.timestamp DESC, events.sequence_no DESC LIMIT ? OFFSET ?"
        params.extend((limit, offset))
        with self._lock:
            rows = _rows(self.conn.execute(sql, params))
        return self._decode_event_rows(rows)

    def session_events(self, session_id: str, limit: int = 1000) -> list[dict[str, Any]]:
        with self._lock:
            rows = _rows(
                self.conn.execute(
                    "SELECT * FROM events WHERE session_id=? ORDER BY sequence_no ASC, timestamp ASC LIMIT ?",
                    (session_id, limit),
                )
            )
        return self._decode_event_rows(rows)

    def search_events(self, query: str, limit: int = 100, project_ids: list[str] | None = None) -> list[dict[str, Any]]:
        project_filter = ""
        project_params: list[Any] = []
        if project_ids is not None:
            if project_ids:
                project_filter = " AND events.session_id IN (SELECT id FROM sessions WHERE project_id IN (" + ",".join("?" for _ in project_ids) + "))"
                project_params.extend(project_ids)
            else:
                project_filter = " AND 1=0"
        rows: list[dict[str, Any]] = []
        with self._lock:
            try:
                rows = _rows(
                    self.conn.execute(
                        f"""SELECT events.* FROM events_fts JOIN events ON events.id=events_fts.event_id
                           WHERE events_fts MATCH ?{project_filter} ORDER BY rank LIMIT ?""",
                        (_fts_query(query), *project_params, limit),
                    )
                )
            except sqlite3.OperationalError:
                rows = []
            # FTS5/unicode61 does not tokenize arbitrary CJK substrings reliably,
            # so substring matching is intentionally kept as a correctness fallback.
            like_rows = _rows(
                self.conn.execute(
                    f"SELECT * FROM events WHERE content_text LIKE ?{project_filter} ORDER BY timestamp DESC LIMIT ?",
                    (f"%{query}%", *project_params, limit),
                )
            )
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for row in [*rows, *like_rows]:
            if row["id"] not in seen:
                seen.add(row["id"])
                merged.append(row)
            if len(merged) >= limit:
                break
        return self._decode_event_rows(merged)

    def _decode_event_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for row in rows:
            row["payload"] = json.loads(row.pop("payload_json") or "{}")
        return rows

    def create_task(self, task: Task) -> str:
        task_id = task.id or str(uuid.uuid4())
        now = utcnow().isoformat()
        with self._lock, self._write_tx():
            self.conn.execute(
                """INSERT INTO tasks
                (id,title,objective,project_id,status,priority,started_at,updated_at,confidence,source,metadata_json)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    task_id,
                    task.title,
                    task.objective,
                    task.project_id,
                    task.status,
                    task.priority,
                    now,
                    now,
                    task.confidence,
                    task.source,
                    _json(task.metadata),
                ),
            )
            self._sync_task_fts_unlocked(task_id)
        return task_id

    def _sync_task_fts_unlocked(self, task_id: str) -> None:
        try:
            row = self.conn.execute("SELECT id, title, objective, project_id FROM tasks WHERE id=?", (task_id,)).fetchone()
            self.conn.execute("DELETE FROM objects_fts WHERE object_type='task' AND object_id=?", (task_id,))
            if row:
                self.conn.execute(
                    "INSERT INTO objects_fts(object_type,object_id,scope_id,title,body) VALUES ('task',?,?,?,?)",
                    (row["id"], row["project_id"] or "", row["title"] or "", row["objective"] or ""),
                )
        except sqlite3.OperationalError:
            pass

    def update_task_status(self, task_id: str, status: str) -> None:
        if status not in {"active", "pending", "completed", "failed", "archived"}:
            raise ValueError(f"unsupported task status: {status}")
        completed_at = utcnow().isoformat() if status in {"completed", "failed"} else None
        with self._lock, self._write_tx():
            self.conn.execute(
                "UPDATE tasks SET status=?, completed_at=COALESCE(?, completed_at), updated_at=? WHERE id=?",
                (status, completed_at, utcnow().isoformat(), task_id),
            )

    def ensure_task(self, title: str, objective: str | None = None, source: str = "system") -> str:
        with self._lock:
            row = self.conn.execute("SELECT id FROM tasks WHERE title=?", (title,)).fetchone()
        if row:
            return row["id"]
        return self.create_task(Task(title=title, objective=objective, source=source))

    def list_tasks(self, status: str | None = None, limit: int | None = 100, project_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM tasks"
        params: list[Any] = []
        where: list[str] = []
        if status:
            where.append("status=?")
            params.append(status)
        if project_id:
            where.append("project_id=?")
            params.append(project_id)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated_at DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        with self._lock:
            rows = _rows(self.conn.execute(sql, params))
        for row in rows:
            row["metadata"] = json.loads(row.pop("metadata_json") or "{}")
            row["sessions"] = self.task_sessions(row["id"])
        return rows

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        result["metadata"] = json.loads(result.pop("metadata_json") or "{}")
        result["sessions"] = self.task_sessions(task_id)
        return result

    def link_task_session(self, task_id: str, session_id: str, relation_type: str = "participant", confidence: float = 1.0) -> None:
        with self._lock, self._write_tx():
            self.conn.execute(
                """INSERT OR IGNORE INTO task_sessions(id,task_id,session_id,relation_type,confidence)
                   VALUES (?,?,?,?,?)""",
                (str(uuid.uuid4()), task_id, session_id, relation_type, confidence),
            )
            self.conn.execute(
                "UPDATE artifacts SET task_id=? WHERE session_id=? AND task_id IS NULL",
                (task_id, session_id),
            )

    def merge_tasks(self, target_task_id: str, source_task_ids: list[str]) -> None:
        with self._lock, self._write_tx():
            for source_id in source_task_ids:
                if source_id == target_task_id:
                    continue
                links = _rows(
                    self.conn.execute(
                        "SELECT session_id,relation_type,confidence FROM task_sessions WHERE task_id=?", (source_id,)
                    )
                )
                for link in links:
                    self.conn.execute(
                        """INSERT OR IGNORE INTO task_sessions(id,task_id,session_id,relation_type,confidence)
                           VALUES (?,?,?,?,?)""",
                        (
                            str(uuid.uuid4()),
                            target_task_id,
                            link["session_id"],
                            link["relation_type"],
                            link["confidence"],
                        ),
                    )
                self.conn.execute("UPDATE artifacts SET task_id=? WHERE task_id=?", (target_task_id, source_id))
                self.conn.execute("UPDATE handoffs SET task_id=? WHERE task_id=?", (target_task_id, source_id))
                # Canvas and task-scoped memory ownership follows the surviving
                # task. Rows are re-homed explicitly instead of relying on a
                # silent cascade delete; conflicting memories remain visible for
                # user review in the Memories page.
                self.conn.execute("UPDATE canvases SET task_id=?, updated_at=? WHERE task_id=?", (target_task_id, utcnow().isoformat(), source_id))
                self.conn.execute("UPDATE memories SET scope_id=?, updated_at=? WHERE scope='task' AND scope_id=?", (target_task_id, utcnow().isoformat(), source_id))
                self.conn.execute("DELETE FROM tasks WHERE id=?", (source_id,))

    def split_task(self, source_task_id: str, session_ids: list[str], new_title: str) -> str:
        new_task_id = self.create_task(Task(title=new_title, source="manual-split"))
        with self._lock, self._write_tx():
            for session_id in session_ids:
                row = self.conn.execute(
                    "SELECT relation_type,confidence FROM task_sessions WHERE task_id=? AND session_id=?",
                    (source_task_id, session_id),
                ).fetchone()
                if not row:
                    continue
                self.conn.execute(
                    "DELETE FROM task_sessions WHERE task_id=? AND session_id=?",
                    (source_task_id, session_id),
                )
                self.conn.execute(
                    """INSERT OR IGNORE INTO task_sessions(id,task_id,session_id,relation_type,confidence)
                       VALUES (?,?,?,?,?)""",
                    (str(uuid.uuid4()), new_task_id, session_id, row["relation_type"], row["confidence"]),
                )
                self.conn.execute("UPDATE artifacts SET task_id=? WHERE task_id=? AND session_id=?", (new_task_id, source_task_id, session_id))
        return new_task_id

    def task_sessions(self, task_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return _rows(
                self.conn.execute(
                    """SELECT sessions.id, sessions.source_session_id, sessions.title, sessions.cwd, sessions.status,
                              sessions.source_path, agent_sources.provider, task_sessions.relation_type,
                              task_sessions.confidence
                       FROM task_sessions
                       JOIN sessions ON sessions.id=task_sessions.session_id
                       JOIN agent_sources ON agent_sources.id=sessions.source_id
                       WHERE task_sessions.task_id=?""",
                    (task_id,),
                )
            )

    def ensure_artifact(
        self,
        *,
        session_id: str,
        path: str,
        name: str | None = None,
        event_id: str | None = None,
        task_id: str | None = None,
        file_type: str | None = None,
        operation: str = "artifact.created",
        size: int | None = None,
        sha256: str | None = None,
    ) -> str:
        with self._lock, self._write_tx():
            existing = self.conn.execute(
                "SELECT id FROM artifacts WHERE session_id=? AND path=? AND operation=?",
                (session_id, path, operation),
            ).fetchone()
            if existing:
                return str(existing["id"])
            artifact_id = str(uuid.uuid4())
            self.conn.execute(
                """INSERT INTO artifacts
                (id,session_id,task_id,event_id,name,path,file_type,operation,size,sha256)
                VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (artifact_id, session_id, task_id, event_id, name or Path(path).name, path, file_type, operation, size, sha256),
            )
            return artifact_id

    def list_artifacts(
        self,
        session_id: str | None = None,
        task_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM artifacts"
        where: list[str] = []
        params: list[Any] = []
        if session_id:
            where.append("session_id=?")
            params.append(session_id)
        if task_id:
            where.append("task_id=?")
            params.append(task_id)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            return _rows(self.conn.execute(sql, params))

    def create_handoff(self, record: HandoffRecord, *, kind: str = "manual") -> str:
        handoff_id = record.id or str(uuid.uuid4())
        if kind not in {"manual", "periodic", "shutdown", "legacy"}:
            raise ValueError(f"unsupported handoff kind: {kind}")

        def _write() -> None:
            project_id = record.project_id
            if project_id is None and record.task_id:
                row = self.conn.execute("SELECT project_id FROM tasks WHERE id=?", (record.task_id,)).fetchone()
                if row:
                    project_id = row["project_id"]
            save_seq = int(self.conn.execute("SELECT COALESCE(MAX(save_seq),0)+1 next FROM handoffs").fetchone()["next"])
            self.conn.execute(
                """INSERT INTO handoffs(id,task_id,project_id,source_session_id,target_agent,package_version,content_json,content_markdown,kind,save_seq)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    handoff_id,
                    record.task_id,
                    project_id,
                    record.source_session_id,
                    record.target_agent,
                    record.package_version,
                    _json(record.content_json),
                    record.content_markdown,
                    kind,
                    save_seq,
                ),
            )

        with self._lock:
            if self.conn.in_transaction:
                _write()
            else:
                with self.conn:
                    _write()
        return handoff_id

    def commit_handoff_atomic(
        self,
        record: HandoffRecord,
        *,
        kind: str = "manual",
        canvas_id: str | None = None,
        canvas_revision: int | None = None,
        output_node_id: str | None = None,
        parent_handoff_id: str | None = None,
        input_hash: str,
        content_hash: str,
        request_operation: str | None = None,
        request_id: str | None = None,
        request_input_hash: str | None = None,
        source_hash: str | None = None,
        generation_hash: str | None = None,
        audit_manifest: dict[str, Any] | None = None,
        source_check: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Write handoff + inputs + request key inside one BEGIN IMMEDIATE tx.

        Any failure rolls the whole transaction back, so a crash after creating
        the handoff can never leave an orphan snapshot behind.
        """
        if record.task_id is None and not (canvas_id and canvas_revision is not None and output_node_id):
            raise ValueError("INVALID_ARGUMENT: standalone handoff requires canvas_id, canvas_revision and output_node_id")
        with self._lock:
            if self.conn.in_transaction:
                self.conn.commit()
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                if request_operation and request_id:
                    row = self.conn.execute(
                        "SELECT * FROM request_keys WHERE operation=? AND request_id=?",
                        (request_operation, request_id),
                    ).fetchone()
                    if row:
                        if row["input_hash"] != request_input_hash:
                            raise ValueError("REVISION_CONFLICT: request_id was already used with different input")
                        if not row["result_id"]:
                            raise ValueError("REQUEST_IN_FLIGHT: request_id is already being processed")
                        existing = self._get_handoff_unlocked(str(row["result_id"]))
                        if existing:
                            self.conn.execute("COMMIT")
                            return existing
                if source_check is not None:
                    source_check()
                handoff_id = self.create_handoff(record, kind=kind)
                self.attach_handoff_input(
                    handoff_id,
                    canvas_id=canvas_id,
                    canvas_revision=canvas_revision,
                    output_node_id=output_node_id,
                    parent_handoff_id=parent_handoff_id,
                    input_hash=input_hash,
                    content_hash=content_hash,
                    source_hash=source_hash,
                    generation_hash=generation_hash,
                    audit_manifest=audit_manifest,
                )
                if request_operation and request_id:
                    self.save_request_key(request_operation, request_id, str(request_input_hash or ""), handoff_id)
                self.conn.execute("COMMIT")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise
        return self.get_handoff(handoff_id) or {"id": handoff_id}

    def list_handoffs(
        self,
        task_id: str | None = None,
        limit: int = 100,
        *,
        kind: str | None = None,
        output_node_id: str | None = None,
        canvas_id: str | None = None,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT handoffs.*, handoff_inputs.canvas_id, handoff_inputs.canvas_revision, handoff_inputs.output_node_id, handoff_inputs.parent_handoff_id FROM handoffs LEFT JOIN handoff_inputs ON handoff_inputs.handoff_id=handoffs.id"
        params: list[Any] = []
        where: list[str] = []
        if output_node_id:
            where.append("handoff_inputs.output_node_id=?")
            params.append(output_node_id)
        if canvas_id:
            where.append("handoff_inputs.canvas_id=?")
            params.append(canvas_id)
        if task_id:
            where.append("handoffs.task_id=?")
            params.append(task_id)
        if project_id:
            where.append("handoffs.project_id=?")
            params.append(project_id)
        if kind:
            where.append("handoffs.kind=?")
            params.append(kind)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY handoffs.save_seq DESC, handoffs.created_at DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = _rows(self.conn.execute(sql, params))
        for row in rows:
            row["content_json"] = json.loads(row.get("content_json") or "{}")
        return rows

    def latest_canvas_handoff(
        self,
        canvas_id: str,
        output_node_id: str,
        project_id: str | None,
    ) -> dict[str, Any] | None:
        """Latest standalone handoff in the same (canvas, output, project_id) chain."""
        with self._lock:
            if project_id is None:
                row = self.conn.execute(
                    """SELECT handoffs.id FROM handoffs
                       JOIN handoff_inputs ON handoff_inputs.handoff_id=handoffs.id
                       WHERE handoffs.task_id IS NULL
                         AND handoffs.project_id IS NULL
                         AND handoff_inputs.canvas_id=?
                         AND handoff_inputs.output_node_id=?
                       ORDER BY handoffs.save_seq DESC LIMIT 1""",
                    (canvas_id, output_node_id),
                ).fetchone()
            else:
                row = self.conn.execute(
                    """SELECT handoffs.id FROM handoffs
                       JOIN handoff_inputs ON handoff_inputs.handoff_id=handoffs.id
                       WHERE handoffs.task_id IS NULL
                         AND handoffs.project_id=?
                         AND handoff_inputs.canvas_id=?
                         AND handoff_inputs.output_node_id=?
                       ORDER BY handoffs.save_seq DESC LIMIT 1""",
                    (project_id, canvas_id, output_node_id),
                ).fetchone()
        return self.get_handoff(str(row["id"])) if row else None

    def get_sync_cursor(self, source_id: str, source_path: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM sync_cursors WHERE source_id=? AND source_path=?", (source_id, source_path)
            ).fetchone()
            return dict(row) if row else None

    def save_sync_cursor(
        self,
        source_id: str,
        source_path: str,
        byte_offset: int,
        file_size: int | None = None,
        file_identity: str | None = None,
        last_line_hash: str | None = None,
        line_offset: int = 0,
        last_modified_at: str | None = None,
        parser_version: str | None = None,
    ) -> None:
        with self._lock, self._write_tx():
            self.conn.execute(
                """INSERT INTO sync_cursors(id,source_id,source_path,file_identity,byte_offset,line_offset,last_line_hash,file_size,last_modified_at,parser_version,last_synced_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(source_id,source_path) DO UPDATE SET
                   file_identity=excluded.file_identity, byte_offset=excluded.byte_offset,
                   line_offset=excluded.line_offset,
                   last_line_hash=excluded.last_line_hash, file_size=excluded.file_size,
                   last_modified_at=excluded.last_modified_at,
                   parser_version=excluded.parser_version,
                   last_synced_at=excluded.last_synced_at""",
                (
                    str(uuid.uuid4()),
                    source_id,
                    source_path,
                    file_identity,
                    byte_offset,
                    line_offset,
                    last_line_hash,
                    file_size,
                    last_modified_at,
                    parser_version,
                    utcnow().isoformat(),
                ),
            )

    def record_parse_error(
        self, source_path: str, line_no: int, error: str, raw_excerpt: str, source_id: str | None = None
    ) -> None:
        excerpt = str(sanitize_value(raw_excerpt[:1000]))
        with self._lock, self._write_tx():
            existing = self.conn.execute(
                """SELECT id FROM parse_errors
                   WHERE COALESCE(source_id,'')=COALESCE(?, '') AND source_path=? AND line_no=? AND error=? AND raw_excerpt=?""",
                (source_id, source_path, line_no, error, excerpt),
            ).fetchone()
            if existing:
                return
            self.conn.execute(
                "INSERT INTO parse_errors(id,source_id,source_path,line_no,error,raw_excerpt) VALUES (?,?,?,?,?,?)",
                (str(uuid.uuid4()), source_id, source_path, line_no, error, excerpt),
            )

    def source_event_counts(self) -> dict[str, int]:
        with self._lock:
            rows = _rows(
                self.conn.execute(
                    """SELECT sessions.source_id, COUNT(events.id) count
                       FROM sessions JOIN events ON events.session_id=sessions.id
                       GROUP BY sessions.source_id"""
                )
            )
        return {str(row["source_id"]): int(row["count"]) for row in rows}

    def list_parse_errors(self, source_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM parse_errors"
        params: list[Any] = []
        if source_id:
            sql += " WHERE source_id=?"
            params.append(source_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            return _rows(self.conn.execute(sql, params))

    def parse_error_counts(self) -> dict[str, int]:
        with self._lock:
            rows = _rows(self.conn.execute("SELECT source_id, COUNT(*) count FROM parse_errors GROUP BY source_id"))
        return {str(row["source_id"]): int(row["count"]) for row in rows if row.get("source_id")}

    def parser_versions(self) -> dict[str, str]:
        versions: dict[str, str] = {}
        with self._lock:
            rows = _rows(self.conn.execute("SELECT source_id, source_metadata FROM sessions ORDER BY updated_at DESC"))
        for row in rows:
            source_id = row.get("source_id")
            if source_id in versions:
                continue
            try:
                metadata = json.loads(row.get("source_metadata") or "{}")
            except json.JSONDecodeError:
                metadata = {}
            version = metadata.get("parser_version")
            if source_id and version:
                versions[source_id] = str(version)
        return versions

    def session_usage(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            row = self.conn.execute(
                """SELECT COALESCE(SUM(input_tokens),0) input_tokens,
                   COALESCE(SUM(output_tokens),0) output_tokens,
                   COALESCE(SUM(cached_tokens),0) cached_tokens,
                   COALESCE(SUM(reasoning_tokens),0) reasoning_tokens,
                   COALESCE(SUM(total_tokens),0) total_tokens,
                   SUM(estimated_cost) estimated_cost,
                   SUM(actual_cost) actual_cost
                   FROM usage_records WHERE session_id=?""",
                (session_id,),
            ).fetchone()
        return dict(row or {})

    def operation_summary(self, day: str | None = None, start_day: str | None = None, end_day: str | None = None) -> dict[str, int]:
        params: list[Any] = []
        conditions: list[str] = []
        if day:
            conditions.append("substr(timestamp,1,10)=?")
            params.append(day)
        if start_day:
            conditions.append("substr(timestamp,1,10)>=?")
            params.append(start_day)
        if end_day:
            conditions.append("substr(timestamp,1,10)<=?")
            params.append(end_day)
        date_filter = "WHERE " + " AND ".join(conditions) if conditions else ""
        with self._lock:
            rows = _rows(
                self.conn.execute(
                    f"SELECT event_type, COUNT(*) count FROM events {date_filter} GROUP BY event_type",
                    params,
                )
            )
        return {str(row["event_type"]): int(row["count"]) for row in rows}

    def usage_summary(self, day: str | None = None, start_day: str | None = None, end_day: str | None = None) -> dict[str, Any]:
        params: list[Any] = []
        conditions: list[str] = []
        if day:
            conditions.append("substr(timestamp,1,10)=?")
            params.append(day)
        if start_day:
            conditions.append("substr(timestamp,1,10)>=?")
            params.append(start_day)
        if end_day:
            conditions.append("substr(timestamp,1,10)<=?")
            params.append(end_day)
        date_filter = "WHERE " + " AND ".join(conditions) if conditions else ""
        with self._lock:
            usage = dict(
                self.conn.execute(
                    f"""SELECT COALESCE(SUM(input_tokens),0) input_tokens,
                       COALESCE(SUM(output_tokens),0) output_tokens,
                       COALESCE(SUM(cached_tokens),0) cached_tokens,
                       COALESCE(SUM(reasoning_tokens),0) reasoning_tokens,
                       COALESCE(SUM(total_tokens),0) total_tokens,
                       SUM(estimated_cost) estimated_cost,
                       SUM(actual_cost) actual_cost
                       FROM usage_records {date_filter}""",
                    params,
                ).fetchone()
                or {}
            )
            by_model = _rows(
                self.conn.execute(
                    f"""SELECT provider, model, COUNT(*) records, COALESCE(SUM(total_tokens),0) total_tokens
                        FROM usage_records {date_filter} GROUP BY provider, model""",
                    params,
                )
            )
        return {"totals": usage, "by_model": by_model}

    def dashboard_stats(self) -> dict[str, Any]:
        with self._lock:
            counts = {
                "sources": self.conn.execute("SELECT COUNT(*) c FROM agent_sources").fetchone()["c"],
                "sessions": self.conn.execute("SELECT COUNT(*) c FROM sessions").fetchone()["c"],
                "events": self.conn.execute("SELECT COUNT(*) c FROM events").fetchone()["c"],
                "tasks": self.conn.execute("SELECT COUNT(*) c FROM tasks").fetchone()["c"],
                "handoffs": self.conn.execute("SELECT COUNT(*) c FROM handoffs").fetchone()["c"],
                "parse_errors": self.conn.execute("SELECT COUNT(*) c FROM parse_errors").fetchone()["c"],
            }
            by_provider = _rows(
                self.conn.execute(
                    """SELECT agent_sources.provider, COUNT(sessions.id) sessions
                       FROM agent_sources LEFT JOIN sessions ON sessions.source_id=agent_sources.id
                       GROUP BY agent_sources.provider"""
                )
            )
            tool_counts = _rows(
                self.conn.execute(
                    """SELECT COALESCE(tool_name,event_type) name, COUNT(*) count FROM events
                       WHERE event_type IN ('tool.call','tool.result','tool.error','command.exec','file.write','mcp.call')
                       GROUP BY COALESCE(tool_name,event_type) ORDER BY count DESC LIMIT 20"""
                )
            )
        return {"counts": counts, "sessions_by_provider": by_provider, "tool_counts": tool_counts}

    @staticmethod
    def _encode_cursor(payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    @staticmethod
    def _decode_cursor(cursor: str) -> dict[str, Any]:
        try:
            padded = cursor + "=" * (-len(cursor) % 4)
            value = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise ValueError("INVALID_ARGUMENT: invalid cursor") from exc
        if not isinstance(value, dict):
            raise ValueError("INVALID_ARGUMENT: invalid cursor")
        return value

    @staticmethod
    def _event_key(row: dict[str, Any]) -> tuple[int, str, str]:
        return (int(row.get("sequence_no") or 0), str(row.get("timestamp") or ""), str(row.get("id") or ""))

    def iter_session_events(self, session_id: str, batch_size: int = 200) -> Iterator[list[dict[str, Any]]]:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        read_conn = sqlite3.connect(self.path, check_same_thread=False)
        read_conn.row_factory = sqlite3.Row
        try:
            read_conn.execute("PRAGMA query_only=ON")
            read_conn.execute("BEGIN")
            cursor = read_conn.execute(
                """SELECT * FROM events WHERE session_id=?
                   ORDER BY sequence_no ASC, timestamp ASC, id ASC""",
                (session_id,),
            )
            while True:
                rows = [dict(row) for row in cursor.fetchmany(batch_size)]
                if not rows:
                    break
                yield self._decode_event_rows(rows)
        finally:
            try:
                read_conn.close()
            except sqlite3.Error:
                pass

    def materialize_session_events(self, session_id: str, batch_size: int = 200) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        events: list[dict[str, Any]] = []
        batches = 0
        for batch in self.iter_session_events(session_id, batch_size=batch_size):
            batches += 1
            events.extend(batch)
        coverage = {
            "complete": True,
            "event_count": len(events),
            "batch_count": batches,
            "ordering": "session.sequence_no,timestamp,id",
        }
        return events, coverage

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        if not row:
            return None
        return self._decode_event_rows([dict(row)])[0]

    def events_by_ids(self, event_ids: list[str]) -> list[dict[str, Any]]:
        if not event_ids:
            return []
        placeholders = ",".join("?" for _ in event_ids)
        with self._lock:
            rows = _rows(self.conn.execute(f"SELECT * FROM events WHERE id IN ({placeholders})", event_ids))
        rows = self._decode_event_rows(rows)
        order = {event_id: index for index, event_id in enumerate(event_ids)}
        return sorted(rows, key=lambda row: order.get(row["id"], len(order)))

    def get_session_events_page(
        self,
        session_id: str,
        *,
        cursor: str | None = None,
        limit: int = 50,
        around_event_id: str | None = None,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 100))
        start_key: tuple[int, str, str] | None = None
        if cursor and around_event_id:
            raise ValueError("INVALID_ARGUMENT: cursor and around_event_id cannot be combined")
        if cursor:
            payload = self._decode_cursor(cursor)
            if payload.get("kind") != "session-events" or payload.get("session_id") != session_id:
                raise ValueError("STALE_CURSOR: cursor belongs to a different session or query")
            key = payload.get("key")
            if not isinstance(key, list) or len(key) != 3:
                raise ValueError("INVALID_ARGUMENT: invalid cursor key")
            start_key = (int(key[0]), str(key[1]), str(key[2]))
        elif around_event_id:
            event = self.get_event(around_event_id)
            if not event or event.get("session_id") != session_id:
                raise KeyError("event not found")
            start_key = self._event_key(event)
        params: list[Any] = [session_id]
        sql = "SELECT * FROM events WHERE session_id=?"
        if start_key:
            id_operator = ">=" if around_event_id else ">"
            sql += f""" AND (sequence_no > ?
                    OR (sequence_no = ? AND timestamp > ?)
                    OR (sequence_no = ? AND timestamp = ? AND id {id_operator} ?))"""
            params.extend([start_key[0], start_key[0], start_key[1], start_key[0], start_key[1], start_key[2]])
        sql += " ORDER BY sequence_no ASC, timestamp ASC, id ASC LIMIT ?"
        params.append(limit + 1)
        with self._lock:
            rows = _rows(self.conn.execute(sql, params))
            total = int(self.conn.execute("SELECT COUNT(*) c FROM events WHERE session_id=?", (session_id,)).fetchone()["c"])
        has_more = len(rows) > limit
        rows = self._decode_event_rows(rows[:limit])
        next_cursor = None
        if has_more and rows:
            next_cursor = self._encode_cursor({"kind": "session-events", "session_id": session_id, "key": list(self._event_key(rows[-1]))})
        return {
            "items": rows,
            "next_cursor": next_cursor,
            "has_more": has_more,
            "warnings": [],
            "coverage": {
                "complete": True,
                "total_events": total,
                "returned_events": len(rows),
                "ordering": "session.sequence_no,timestamp,id",
            },
        }

    def session_event_count(self, session_id: str) -> int:
        with self._lock:
            row = self.conn.execute("SELECT COUNT(*) c FROM events WHERE session_id=?", (session_id,)).fetchone()
        return int(row["c"])

    def list_projects_detailed(self, query: str | None = None, limit: int | None = 100) -> list[dict[str, Any]]:
        sql = """SELECT projects.*, MAX(sessions.updated_at) last_activity_at,
                   (SELECT MAX(last_sync_at) FROM agent_sources) last_sync_at,
                   COUNT(DISTINCT sessions.id) session_count
                 FROM projects
                 LEFT JOIN sessions ON sessions.project_id=projects.id"""
        params: list[Any] = []
        if query:
            sql += " WHERE projects.name LIKE ?"
            params.append(f"%{query}%")
        sql += " GROUP BY projects.id ORDER BY COALESCE(last_activity_at, projects.updated_at) DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        with self._lock:
            return _rows(self.conn.execute(sql, params))

    def update_task_fields(self, task_id: str, **fields: Any) -> None:
        allowed = {"title", "objective", "project_id", "status", "priority", "metadata"}
        updates: list[str] = []
        params: list[Any] = []
        if "status" in fields and fields["status"] is not None:
            status = fields.pop("status")
            self.update_task_status(task_id, status)
        for key, value in fields.items():
            if key not in allowed or value is None:
                continue
            if key == "metadata":
                existing = self.get_task(task_id) or {}
                merged = {**(existing.get("metadata") or {}), **(value or {})}
                updates.append("metadata_json=?")
                params.append(_json(merged))
            else:
                updates.append(f"{key}=?")
                params.append(value)
        if updates:
            updates.append("updated_at=?")
            params.append(utcnow().isoformat())
            params.append(task_id)
            with self._lock, self._write_tx():
                self.conn.execute(f"UPDATE tasks SET {', '.join(updates)} WHERE id=?", params)
                self._sync_task_fts_unlocked(task_id)


    def get_task_session_link(self, task_id: str, session_id: str, relation_type: str = "participant") -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM task_sessions WHERE task_id=? AND session_id=? AND relation_type=?",
                (task_id, session_id, relation_type),
            ).fetchone()
            return dict(row) if row else None

    def delete_task_session_link_by_id(self, link_id: str) -> bool:
        with self._lock, self._write_tx():
            cursor = self.conn.execute("DELETE FROM task_sessions WHERE id=?", (link_id,))
            return cursor.rowcount > 0

    def unlink_task_session(self, task_id: str, session_id: str, relation_type: str = "participant") -> bool:
        with self._lock, self._write_tx():
            cursor = self.conn.execute(
                "DELETE FROM task_sessions WHERE task_id=? AND session_id=? AND relation_type=?",
                (task_id, session_id, relation_type),
            )
            return cursor.rowcount > 0

    def set_task_candidate_review(self, task_id: str, session_id: str, action: str, link_id: str | None = None) -> dict[str, Any]:
        if action not in {"link", "ignore", "reset"}:
            raise ValueError("action must be link, ignore or reset")
        now = utcnow().isoformat()
        with self._lock, self._write_tx():
            self.conn.execute(
                """INSERT INTO task_candidate_reviews(id,task_id,session_id,action,link_id,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(task_id,session_id) DO UPDATE SET action=excluded.action,
                   link_id=excluded.link_id, updated_at=excluded.updated_at""",
                (str(uuid.uuid4()), task_id, session_id, action, link_id, now, now),
            )
            row = self.conn.execute(
                "SELECT * FROM task_candidate_reviews WHERE task_id=? AND session_id=?",
                (task_id, session_id),
            ).fetchone()
            return dict(row)

    def task_candidate_reviews(self, task_id: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = _rows(self.conn.execute("SELECT * FROM task_candidate_reviews WHERE task_id=?", (task_id,)))
        return {str(row["session_id"]): row for row in rows}

    def get_request_key(self, operation: str, request_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM request_keys WHERE operation=? AND request_id=?",
                (operation, request_id),
            ).fetchone()
            return dict(row) if row else None

    def save_request_key(self, operation: str, request_id: str, input_hash: str, result_id: str | None) -> dict[str, Any]:
        def _write() -> dict[str, Any]:
            existing = self.conn.execute(
                "SELECT * FROM request_keys WHERE operation=? AND request_id=?",
                (operation, request_id),
            ).fetchone()
            if existing:
                row = dict(existing)
                if row["input_hash"] != input_hash:
                    raise ValueError("REVISION_CONFLICT: request_id was already used with different input")
                if result_id and not row.get("result_id"):
                    self.conn.execute(
                        "UPDATE request_keys SET result_id=? WHERE operation=? AND request_id=?",
                        (result_id, operation, request_id),
                    )
                    row["result_id"] = result_id
                return row
            self.conn.execute(
                "INSERT INTO request_keys(operation,request_id,input_hash,result_id) VALUES (?,?,?,?)",
                (operation, request_id, input_hash, result_id),
            )
            return {"operation": operation, "request_id": request_id, "input_hash": input_hash, "result_id": result_id}

        with self._lock:
            if self.conn.in_transaction:
                return _write()
            with self.conn:
                return _write()

    def claim_request_key(self, operation: str, request_id: str, input_hash: str) -> tuple[str, dict[str, Any]]:
        """Atomically reserve an idempotency key before doing the work.

        Returns (state, row):
          - "existing": a finished result is stored; return it to the caller.
          - "reserved": this caller owns the in-flight reservation and must
            call save_request_key with the result_id, or release_request_key
            when the work fails.
          - "in_flight": another caller holds the reservation.
        Raises ValueError("REVISION_CONFLICT...") when the input differs.
        """
        with self._lock, self._write_tx():
            row = self.conn.execute(
                "SELECT * FROM request_keys WHERE operation=? AND request_id=?",
                (operation, request_id),
            ).fetchone()
            if row:
                data = dict(row)
                if data["input_hash"] != input_hash:
                    raise ValueError("REVISION_CONFLICT: request_id was already used with different input")
                return ("existing" if data.get("result_id") else "in_flight", data)
            self.conn.execute(
                "INSERT INTO request_keys(operation,request_id,input_hash,result_id) VALUES (?,?,?,NULL)",
                (operation, request_id, input_hash),
            )
            return ("reserved", {"operation": operation, "request_id": request_id, "input_hash": input_hash, "result_id": None})

    def release_request_key(self, operation: str, request_id: str) -> None:
        with self._lock, self._write_tx():
            self.conn.execute(
                "DELETE FROM request_keys WHERE operation=? AND request_id=? AND result_id IS NULL",
                (operation, request_id),
            )

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self.conn.execute("SELECT value_json FROM app_settings WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value_json"])
        except json.JSONDecodeError:
            return default

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock, self._write_tx():
            self.conn.execute(
                """INSERT INTO app_settings(key,value_json,updated_at) VALUES (?,?,?)
                   ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,updated_at=excluded.updated_at""",
                (key, _json(value), utcnow().isoformat()),
            )

    def _get_handoff_unlocked(self, handoff_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM handoffs WHERE id=?", (handoff_id,)).fetchone()
        if not row:
            return None
        result = dict(row)
        input_row = self.conn.execute("SELECT * FROM handoff_inputs WHERE handoff_id=?", (handoff_id,)).fetchone()
        result["content_json"] = json.loads(result.get("content_json") or "{}")
        if input_row:
            result["input"] = dict(input_row)
            audit_manifest_raw = result["input"].pop("audit_manifest_json", None)
            try:
                result["audit_manifest"] = json.loads(audit_manifest_raw) if audit_manifest_raw else {}
            except (TypeError, ValueError):
                result["audit_manifest"] = {}
        else:
            result["audit_manifest"] = {}
        return result

    def get_handoff(self, handoff_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._get_handoff_unlocked(handoff_id)

    def latest_handoff(self, task_id: str, kind: str | None = None) -> tuple[dict[str, Any] | None, list[str]]:
        warnings: list[str] = []
        with self._lock:
            if kind and kind != "any":
                row = self.conn.execute(
                    "SELECT id FROM handoffs WHERE task_id=? AND kind=? ORDER BY save_seq DESC LIMIT 1",
                    (task_id, kind),
                ).fetchone()
            elif kind == "any":
                row = self.conn.execute(
                    "SELECT id FROM handoffs WHERE task_id=? ORDER BY save_seq DESC LIMIT 1",
                    (task_id,),
                ).fetchone()
            else:
                row = self.conn.execute(
                    "SELECT id FROM handoffs WHERE task_id=? AND kind='manual' ORDER BY save_seq DESC LIMIT 1",
                    (task_id,),
                ).fetchone()
                if not row:
                    row = self.conn.execute(
                        "SELECT id FROM handoffs WHERE task_id=? ORDER BY save_seq DESC LIMIT 1",
                        (task_id,),
                    ).fetchone()
                    if row:
                        warnings.append("manual handoff not found; returned latest checkpoint")
                if row:
                    newer = self.conn.execute(
                        "SELECT id,kind,created_at FROM handoffs WHERE task_id=? AND save_seq>(SELECT save_seq FROM handoffs WHERE id=?) ORDER BY save_seq DESC LIMIT 1",
                        (task_id, row["id"]),
                    ).fetchone()
                    if newer:
                        warnings.append(f"newer checkpoint exists: {newer['id']} at {newer['created_at']}")
        return (self.get_handoff(str(row["id"])) if row else None), warnings

    def attach_handoff_input(
        self,
        handoff_id: str,
        *,
        canvas_id: str | None,
        canvas_revision: int | None,
        output_node_id: str | None,
        parent_handoff_id: str | None,
        input_hash: str,
        content_hash: str,
        source_hash: str | None = None,
        generation_hash: str | None = None,
        audit_manifest: dict[str, Any] | None = None,
    ) -> None:
        def _write() -> None:
            self.conn.execute(
                """INSERT OR REPLACE INTO handoff_inputs
                   (handoff_id,canvas_id,canvas_revision,output_node_id,parent_handoff_id,input_hash,content_hash,
                    source_hash,generation_hash,audit_manifest_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (handoff_id, canvas_id, canvas_revision, output_node_id, parent_handoff_id, input_hash, content_hash,
                 source_hash, generation_hash, _json(audit_manifest or {})),
            )

        with self._lock:
            if self.conn.in_transaction:
                _write()
            else:
                with self.conn:
                    _write()

    def compare_rows_updated_after(self, table: str, column: str, row_id: str, timestamp: str) -> bool:
        if not re.fullmatch(r"[a-z_]+", table) or not re.fullmatch(r"[a-z_]+", column):
            raise ValueError("invalid table or column")
        with self._lock:
            row = self.conn.execute(f"SELECT {column} value FROM {table} WHERE id=?", (row_id,)).fetchone()
        return bool(row and str(row["value"] or "") > timestamp)
