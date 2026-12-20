from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from mcp.server.fastmcp import FastMCP

from packages.contracts.events import utcnow
from services.core.canvas_engine.engine import CanvasEngine, stable_hash
from services.core.context_engine.engine import ContextEngine
from services.core.context_engine.preview import ContextError, ContextPreviewService
from services.core.database.store import SQLiteStore, resolve_db_path
from services.core.llm.policy import remote_denial, remote_denial_for_scope
from services.core.memory_engine.engine import MemoryEngine
from services.core.report_engine.engine import ReportEngine

MAX_RESPONSE_CHARS = 256 * 1024
MAX_EVENT_CHARS = 8000


def denied(message: str = "NOT_FOUND") -> ValueError:
    return ValueError(message)


class MCPReadOnlyServer:
    def __init__(self, store: SQLiteStore):
        self.store = store
        self.context = ContextEngine(store)
        self.reports = ReportEngine(store)
        self.memories = MemoryEngine(store)
        self.canvases = CanvasEngine(store)
        self.previews = ContextPreviewService(store)
        self.policy = self._load_policy()

    def _load_policy(self) -> dict[str, Any]:
        configured: dict[str, Any] = {}
        with self.store._lock:
            row = self.store.conn.execute("SELECT value_json FROM app_settings WHERE key='mcp_policy'").fetchone()
            project_row = self.store.conn.execute("SELECT value_json FROM app_settings WHERE key='project_policies'").fetchone()
        for key, setting_row in (("mcp_policy", row), ("project_policies", project_row)):
            if not setting_row:
                continue
            try:
                parsed_setting = json.loads(setting_row["value_json"])
            except (TypeError, json.JSONDecodeError) as exc:
                raise RuntimeError(f"{key} is corrupted; repair local settings before starting MCP") from exc
            if not isinstance(parsed_setting, dict):
                raise RuntimeError(f"{key} is corrupted; expected an object")
            if key == "mcp_policy":
                configured = parsed_setting
        env_projects = os.environ.get("AMH_MCP_PROJECT_IDS")
        project_ids = configured.get("project_ids")
        if env_projects is not None:
            project_ids = [item for item in env_projects.split(",") if item]
        if project_ids is not None and not isinstance(project_ids, list):
            raise RuntimeError("mcp_policy is corrupted; project_ids must be a list or null")
        return {
            "project_ids": project_ids,
            "read_only": bool(configured.get("read_only")) or os.environ.get("AMH_MCP_READ_ONLY", "").lower() in {"1", "true", "yes"},
            "write_snapshots": bool(configured.get("write_snapshots", True)),
            "remote_allowed": bool(configured.get("remote_allowed", False)),
        }

    def _project_allowed(self, project_id: str | None) -> bool:
        allowed = self.policy.get("project_ids")
        if allowed is None:
            return True
        return bool(project_id and project_id in allowed)

    def _check_project(self, project_id: str | None) -> None:
        if not self._project_allowed(project_id):
            raise denied("NOT_FOUND: resource is outside the configured MCP project scope or does not exist")

    def _check_session(self, session_id: str) -> dict[str, Any]:
        session = self.store.get_session(session_id)
        if not session:
            raise denied("NOT_FOUND: session not found")
        self._check_project(session.get("project_id"))
        return session

    def _check_task(self, task_id: str) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if not task:
            raise denied("NOT_FOUND: task not found")
        self._check_project(task.get("project_id"))
        return task

    def _public_event(self, event: dict[str, Any]) -> dict[str, Any]:
        item = dict(event)
        # MCP consumers receive the redacted searchable text and stable source
        # coordinates, not raw provider payloads or storage-internal hashes.
        item.pop("payload", None)
        item.pop("payload_json", None)
        item.pop("payload_hash", None)
        item.pop("source_ref", None)
        return item

    def _remote_allowed_for_task(self, task: dict[str, Any]) -> bool:
        return remote_denial(self.store, task, instance_allowed=self.policy.get("remote_allowed")) is None

    def _scope_hash(self, *parts: Any) -> str:
        return hashlib.sha256(
            json_dumps({"project_ids": self.policy.get("project_ids"), "parts": parts}).encode("utf-8")
        ).hexdigest()[:24]

    def _project_filter_ids(self, project_id: str | None) -> list[str] | None:
        """Effective project filter pushed into SQL: explicit request wins,
        otherwise the instance allow-list applies, otherwise no restriction."""
        if project_id:
            self._check_project(project_id)
            return [project_id]
        allowed = self.policy.get("project_ids")
        return list(allowed) if allowed is not None else None

    def _memory_is_effective(self, memory: dict[str, Any]) -> bool:
        if memory.get("state") != "confirmed":
            return False
        if memory.get("expires_at") and str(memory["expires_at"]) <= utcnow().isoformat():
            return False
        if memory.get("conflicts"):
            return False
        return True

    def _filter_evidence(self, evidence: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drop evidence quotes whose source session is outside this instance's scope."""
        output = []
        for item in evidence or []:
            session_id = item.get("session_id")
            session = self.store.get_session(str(session_id)) if session_id else None
            if not session or not self._project_allowed(session.get("project_id")):
                continue
            output.append(item)
        return output

    def _public_memory(self, memory: dict[str, Any]) -> dict[str, Any]:
        result = dict(memory)
        result.pop("revisions", None)
        result["evidence"] = self._filter_evidence(memory.get("evidence") or [])
        result["conflicts"] = []
        return result

    def _memory_scope_allowed(self, memory: dict[str, Any]) -> bool:
        scope = memory.get("scope")
        if scope == "project":
            return self._project_allowed(memory.get("scope_id"))
        if scope == "task":
            task = self.store.get_task(str(memory.get("scope_id")))
            return bool(task) and self._project_allowed(task.get("project_id"))
        return memory.get("kind") == "preference"

    def _handoff_sources_allowed(self, handoff: dict[str, Any]) -> bool:
        """Verify every source embedded in a stored snapshot is still visible."""
        content = handoff.get("content_json") or {}
        project_ids: set[str | None] = set()

        def session_project(session_id: Any) -> str | None | bool:
            if not session_id:
                return None
            session = self.store.get_session(str(session_id))
            if not session:
                return False
            return session.get("project_id")

        for source in content.get("source_sessions") or []:
            project = session_project(source.get("session_id"))
            if project is False:
                return False
            project_ids.add(project)
        for claim in content.get("claims") or []:
            if claim.get("memory_id"):
                memory = self.memories.get_memory(str(claim["memory_id"]))
                if not memory or not self._memory_scope_allowed(memory):
                    return False
            for evidence in claim.get("evidence") or []:
                project = session_project(evidence.get("session_id"))
                if project is False:
                    return False
                if project is not None:
                    project_ids.add(project)
        return all(self._project_allowed(project_id) for project_id in project_ids)

    def _canvas_node_project(self, node: dict[str, Any]) -> tuple[set[str | None], bool]:
        """Return referenced project ids and whether every reference is verifiable."""
        data = node.get("data") or {}
        node_type = node.get("type")
        projects: set[str | None] = set()
        verifiable = True
        if node_type == "session":
            session = self.store.get_session(str(data.get("session_id") or ""))
            if not session:
                verifiable = False
            else:
                projects.add(session.get("project_id"))
        elif node_type == "excerpt":
            for event_id in data.get("event_ids") or []:
                event = self.store.get_event(str(event_id))
                if not event:
                    verifiable = False
                    continue
                session = self.store.get_session(str(event.get("session_id") or ""))
                if not session:
                    verifiable = False
                else:
                    projects.add(session.get("project_id"))
        elif node_type == "memory":
            memory = self.memories.get_memory(str(data.get("memory_id") or ""))
            if not memory:
                verifiable = False
            elif memory.get("scope") == "project":
                projects.add(memory.get("scope_id"))
            elif memory.get("scope") == "task":
                task = self.store.get_task(str(memory.get("scope_id")))
                if not task:
                    verifiable = False
                else:
                    projects.add(task.get("project_id"))
        elif node_type == "artifact":
            artifact_id = str(data.get("artifact_id") or "")
            if artifact_id:
                with self.store._lock:
                    row = self.store.conn.execute(
                        "SELECT session_id FROM artifacts WHERE id=?", (artifact_id,)
                    ).fetchone()
                if not row:
                    verifiable = False
                else:
                    session = self.store.get_session(str(row["session_id"]))
                    if not session:
                        verifiable = False
                    else:
                        projects.add(session.get("project_id"))
        return projects, verifiable

    def _filter_canvas_graph(self, graph: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
        nodes = list(graph.get("nodes") or [])
        kept: list[dict[str, Any]] = []
        dropped: list[str] = []
        allowed_node_ids: set[str] = set()
        for node in nodes:
            projects, verifiable = self._canvas_node_project(node)
            if verifiable and all(self._project_allowed(project_id) for project_id in projects):
                kept.append(node)
                allowed_node_ids.add(str(node.get("id")))
            else:
                dropped.append(str(node.get("id")))
        edges = [
            edge
            for edge in graph.get("edges") or []
            if str(edge.get("source")) in allowed_node_ids and str(edge.get("target")) in allowed_node_ids
        ]
        return {**graph, "nodes": kept, "edges": edges}, dropped

    def _filter_events_by_project(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        allowed = self.policy.get("project_ids")
        if allowed is None:
            return events
        output = []
        for event in events:
            session = self.store.get_session(event.get("session_id"))
            if session and self._project_allowed(session.get("project_id")):
                output.append(event)
        return output

    def _page(self, items: list[dict[str, Any]], *, kind: str, limit: int, cursor: str | None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        limit = max(1, min(int(limit), 100))
        offset = 0
        if cursor:
            try:
                payload = self.store._decode_cursor(cursor)
                if payload.get("kind") != kind:
                    raise ValueError
                offset = int(payload.get("offset") or 0)
                for key, expected in (extra or {}).items():
                    if payload.get(key) != expected:
                        raise ValueError("cursor query or authorization scope changed")
            except (ValueError, TypeError) as exc:
                raise ValueError("STALE_CURSOR: invalid cursor") from exc
        page = items[offset:offset + limit]
        has_more = offset + limit < len(items)
        next_cursor = self.store._encode_cursor({"kind": kind, "offset": offset + limit, **(extra or {})}) if has_more else None
        return {"items": page, "next_cursor": next_cursor, "has_more": has_more, "warnings": []}

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        params = params or {}
        # Policies are re-read on every call so revocation takes effect without
        # restarting the MCP process. Cursor scope hashes change with the
        # policy, which invalidates cursors issued under the old scope.
        self.policy = self._load_policy()
        if method == "search_history":
            limit = params.get("limit", 20)
            filter_ids = self._project_filter_ids(params.get("project_id"))
            events = self.store.search_events(
                params["query"], max(1, min(limit * 2, 100)), project_ids=filter_ids
            )
            public = []
            for event in events[:limit]:
                item = self._public_event(event)
                text = str(item.get("content_text") or "")
                if len(text) > MAX_EVENT_CHARS:
                    item["content_text"] = text[:MAX_EVENT_CHARS]
                    item["next_text_offset"] = MAX_EVENT_CHARS
                    item["truncated"] = True
                public.append(item)
            return public
        if method == "get_session":
            session = self._check_session(params["session_id"])
            if params.get("include_events", True):
                page = self.store.get_session_events_page(session["id"], limit=20)
                session["events"] = [self._public_event(event) for event in page["items"]]
                session["has_more"] = page["has_more"]
                session["next_cursor"] = page["next_cursor"]
                session["coverage"] = page["coverage"]
            return session
        if method == "get_task_context":
            task = self._check_task(params["task_id"])
            use_llm = bool(params.get("use_llm", False))
            if use_llm and not self._remote_allowed_for_task(task):
                raise PermissionError("REMOTE_DISABLED: remote model access is disabled for this MCP instance or project")
            return self.context.build_package(params["task_id"], use_llm=use_llm).model_dump(mode="json")
        if method == "list_tasks":
            if params.get("project_id"):
                self._check_project(params["project_id"])
            tasks = self.store.list_tasks(status=params.get("status"), project_id=params.get("project_id"), limit=params.get("limit", 100))
            allowed = self.policy.get("project_ids")
            if allowed is not None:
                tasks = [task for task in tasks if task.get("project_id") in allowed]
            return tasks
        if method == "get_pending_tasks":
            tasks = self.store.list_tasks(status="active", project_id=params.get("project_id"), limit=params.get("limit", 100))
            if params.get("include_pending"):
                tasks.extend(self.store.list_tasks(status="pending", project_id=params.get("project_id"), limit=params.get("limit", 100)))
            allowed = self.policy.get("project_ids")
            if allowed is not None:
                tasks = [task for task in tasks if task.get("project_id") in allowed]
            return tasks
        if method == "search_similar_tasks":
            query = params.get("query", "").lower()
            tasks = self.store.list_tasks(project_id=params.get("project_id"), limit=None)
            allowed = self.policy.get("project_ids")
            return [
                task
                for task in tasks
                if (allowed is None or task.get("project_id") in allowed)
                and (query in (task.get("title") or "").lower() or query in (task.get("objective") or "").lower())
            ]
        if method == "create_handoff":
            if self.policy.get("read_only") or not self.policy.get("write_snapshots"):
                raise PermissionError("WRITE_DISABLED: this MCP instance is fully read-only")
            task = self._check_task(params["task_id"])
            use_llm = bool(params.get("use_llm", False))
            if use_llm and not self._remote_allowed_for_task(task):
                raise PermissionError("REMOTE_DISABLED: remote model access is disabled for this MCP instance or project")
            request_id = params.get("request_id")
            if params.get("preview_id"):
                operation = "context-commit"
                operation_input = stable_hash(
                    {
                        "preview_id": str(params["preview_id"]),
                        "input_hash": str(params.get("input_hash")),
                        "content_hash": str(params.get("content_hash")),
                    }
                )
            else:
                operation = "mcp-create-handoff"
                operation_input = str(
                    params.get("input_hash")
                    or f"legacy:{task['id']}:{params.get('target_agent')}:{params.get('source_session_id')}:{bool(use_llm)}"
                )
            if request_id:
                existing = self.store.get_request_key(operation, request_id)
                if existing:
                    if existing["input_hash"] != operation_input:
                        raise ValueError("REVISION_CONFLICT: request_id was already used with different input")
                    if not existing.get("result_id"):
                        raise ValueError("REQUEST_IN_FLIGHT: request_id is already being processed")
                    handoff = self.store.get_handoff(str(existing["result_id"]))
                    if handoff:
                        handoff.pop("audit_manifest", None)
                        return handoff
            if params.get("preview_id"):
                preview_task_id = self.previews.cached_task_id(str(params["preview_id"]))
                if preview_task_id != params["task_id"]:
                    raise ValueError("INVALID_ARGUMENT: preview_id is missing, expired, or belongs to a different task")
                handoff = self.previews.commit(
                    params["preview_id"],
                    params.get("input_hash"),
                    params.get("content_hash"),
                    request_id=request_id,
                    request_operation=operation,
                    request_input_hash=operation_input,
                )
                handoff.pop("audit_manifest", None)
                return handoff
            record = self.context.create_handoff(
                params["task_id"],
                params.get("target_agent"),
                params.get("source_session_id"),
                use_llm=use_llm,
                request_operation=operation if request_id else None,
                request_id=request_id,
                request_input_hash=operation_input if request_id else None,
            )
            return {"id": record.id, "content_json": record.content_json, "content_markdown": record.content_markdown}
        if method == "get_daily_report":
            if self.policy.get("project_ids") is not None:
                raise PermissionError("REMOTE_DISABLED: project-restricted MCP policy cannot safely aggregate daily reports")
            return self.reports.daily_report(params.get("day"))
        if method == "get_agent_usage":
            if self.policy.get("project_ids") is not None:
                raise PermissionError("REMOTE_DISABLED: project-restricted MCP policy cannot safely aggregate usage")
            return self.store.usage_summary(params.get("day"))
        if method == "list_projects":
            rows = self.store.list_projects_detailed(query=params.get("query"), limit=None)
            rows = [row for row in rows if self._project_allowed(row.get("id"))]
            summaries = [
                {
                    "id": row["id"],
                    "name": row.get("name"),
                    "last_activity_at": row.get("last_activity_at"),
                    "last_sync_at": row.get("last_sync_at"),
                    "session_count": row.get("session_count"),
                }
                for row in rows
            ]
            return self._page(
                summaries,
                kind="mcp-projects",
                limit=params.get("limit", 20),
                cursor=params.get("cursor"),
                extra={"scope_hash": self._scope_hash("list_projects", params.get("query"))},
            )
        if method == "list_sessions":
            if params.get("task_id"):
                self._check_task(str(params["task_id"]))
            filter_ids = self._project_filter_ids(params.get("project_id"))
            rows = self.store.list_sessions(
                provider=params.get("provider"),
                project_ids=filter_ids,
                task_id=params.get("task_id"),
                limit=None,
            )
            summaries = [
                {
                    "id": row["id"],
                    "provider": row.get("provider"),
                    "title": row.get("title"),
                    "status": row.get("status"),
                    "started_at": row.get("started_at"),
                    "updated_at": row.get("updated_at"),
                    "project_id": row.get("project_id"),
                }
                for row in rows
            ]
            version = hashlib.sha256(
                json_dumps(
                    {
                        "count": len(rows),
                        "first": rows[0].get("updated_at") if rows else None,
                        "last": rows[-1].get("updated_at") if rows else None,
                    }
                ).encode("utf-8")
            ).hexdigest()[:16]
            return self._page(
                summaries,
                kind="mcp-sessions",
                limit=params.get("limit", 20),
                cursor=params.get("cursor"),
                extra={
                    "scope_hash": self._scope_hash(
                        "list_sessions",
                        params.get("project_id"),
                        params.get("task_id"),
                        params.get("provider"),
                        version,
                    )
                },
            )
        if method == "get_session_events":
            return self._get_session_events(params)
        if method == "get_handoff":
            return self._get_handoff(params)
        if method == "search_memories":
            project_id = params.get("project_id")
            task_id = params.get("task_id")
            self._check_project(project_id)
            if task_id:
                task = self._check_task(str(task_id))
                if task.get("project_id") != project_id:
                    raise denied("NOT_FOUND: task does not belong to the requested project")
            effective = self.memories.search_memories_effective(
                project_id=str(project_id), query=params.get("query"), task_id=task_id, kind=params.get("kind")
            )
            return effective[: max(1, min(int(params.get("limit", 20)), 100))]
        if method == "search_memories_page":
            project_id = params.get("project_id")
            task_id = params.get("task_id")
            self._check_project(project_id)
            if task_id:
                task = self._check_task(str(task_id))
                if task.get("project_id") != project_id:
                    raise denied("NOT_FOUND: task does not belong to the requested project")
            effective = self.memories.search_memories_effective(
                project_id=str(project_id), query=params.get("query"), task_id=task_id, kind=params.get("kind")
            )
            return self._page(
                effective,
                kind="mcp-memory-search",
                limit=params.get("limit", 20),
                cursor=params.get("cursor"),
                extra={
                    "scope_hash": self._scope_hash(
                        "search_memories_page",
                        project_id,
                        task_id,
                        params.get("query"),
                        params.get("kind"),
                    )
                },
            )
        if method == "get_memory":
            memory = self.memories.get_memory(params["memory_id"], revision=params.get("revision"))
            if not memory:
                raise denied("NOT_FOUND: memory not found")
            if memory["scope"] == "project":
                self._check_project(memory["scope_id"])
            elif memory["scope"] == "task":
                self._check_task(memory["scope_id"])
            elif memory["scope"] == "global" and memory.get("kind") != "preference":
                raise denied("NOT_FOUND: memory not found")
            if params.get("revision") and int(params["revision"]) < int(memory["current_revision"]):
                return {"stale": True, "replacement_id": memory["id"], "current_revision": memory["current_revision"], "state": memory["state"]}
            if not self._memory_is_effective(memory):
                raise denied("NOT_FOUND: memory not found")
            return self._public_memory(memory)
        if method == "list_canvases":
            task_id = params.get("task_id")
            project_id = params.get("project_id")
            if task_id:
                task = self._check_task(task_id)
                if project_id and task.get("project_id") != project_id:
                    raise denied("NOT_FOUND: canvas scope mismatch")
            elif project_id:
                self._check_project(project_id)
            else:
                raise ValueError("INVALID_ARGUMENT: task_id or project_id is required")
            page = self.canvases.canvas_page(
                task_id=task_id,
                project_id=project_id,
                limit=params.get("limit", 20),
                cursor=params.get("cursor"),
                scope=self._scope_hash("list_canvases", task_id, project_id),
            )
            page["items"] = [
                {key: row[key] for key in ("id", "title", "project_id", "task_id", "current_revision", "outputs")}
                for row in page["items"]
                if row.get("project_id") or (task_id and row.get("task_id") == task_id)
            ]
            return page
        if method == "get_canvas":
            canvas = self.canvases.get_canvas(params["canvas_id"], revision=params.get("revision"))
            if not canvas:
                raise denied("NOT_FOUND: canvas not found")
            if canvas.get("task_id"):
                task = self._check_task(canvas["task_id"])
                if canvas.get("project_id"):
                    self._check_project(canvas["project_id"])
                elif task.get("project_id"):
                    self._check_project(task["project_id"])
            else:
                if not canvas.get("project_id"):
                    raise denied("NOT_FOUND: unattributed draft canvas is not accessible via MCP")
                self._check_project(canvas["project_id"])
            graph = canvas.get("graph") or {}
            graph, dropped = self._filter_canvas_graph(graph)
            nodes = []
            for node in graph.get("nodes", []):
                data = dict(node.get("data") or {})
                data.pop("text", None)
                nodes.append({**node, "data": data})
            return {
                "id": canvas["id"],
                "task_id": canvas["task_id"],
                "project_id": canvas.get("project_id"),
                "title": canvas["title"],
                "revision": canvas["revision"],
                "nodes": nodes,
                "edges": graph.get("edges") or [],
                "validation": canvas.get("validation"),
                "output_node_id": params.get("output_node_id"),
                "omitted_nodes": dropped,
            }
        if method == "preview_context":
            from packages.contracts.contexts import ContextPreviewRequest

            task_id = params.get("task_id")
            canvas_id = params.get("canvas_id")
            use_llm = bool(params.get("use_llm", False))
            if task_id:
                task = self._check_task(task_id)
                if canvas_id:
                    canvas = self.canvases.get_canvas(str(canvas_id), revision=params.get("canvas_revision"))
                    if not canvas:
                        raise denied("NOT_FOUND: canvas not found")
                    resolved_pid = canvas.get("project_id") or task.get("project_id")
                    if resolved_pid:
                        self._check_project(resolved_pid)
                if use_llm and not self._remote_allowed_for_task(task):
                    raise PermissionError("REMOTE_DISABLED: remote compression is disabled for this MCP instance or project")
            elif canvas_id:
                canvas = self.canvases.get_canvas(str(canvas_id), revision=params.get("canvas_revision"))
                if not canvas or not canvas.get("project_id"):
                    raise denied("NOT_FOUND: canvas not found or not accessible via MCP")
                self._check_project(canvas["project_id"])
                source_project_ids: list[str | None] = []
                if params.get("canvas_revision") is not None and params.get("output_node_id"):
                    resolved = self.canvases.resolve_output_sources(
                        str(canvas_id), int(params["canvas_revision"]), str(params["output_node_id"])
                    )
                    source_project_ids = list(resolved.get("source_project_ids") or [])
                    if any(pid is None or pid != canvas["project_id"] for pid in source_project_ids):
                        raise denied("NOT_FOUND: canvas contains sources outside the authorized project")
                if use_llm:
                    denial = remote_denial_for_scope(
                        self.store,
                        canvas["project_id"],
                        instance_allowed=self.policy.get("remote_allowed"),
                        source_project_ids=source_project_ids,
                        require_attributed_sources=True,
                    )
                    if denial:
                        raise PermissionError(denial)
            else:
                raise ValueError("INVALID_ARGUMENT: task_id or canvas_id+canvas_revision+output_node_id is required")
            request = ContextPreviewRequest(
                task_id=task_id,
                canvas_id=canvas_id,
                canvas_revision=params.get("canvas_revision"),
                output_node_id=params.get("output_node_id"),
                target_agent=params.get("target_agent"),
                model=params.get("model"),
                purpose=params.get("purpose", "continue"),
                budget_tokens=params.get("budget_tokens", 8000),
                strict=params.get("strict", False),
                use_llm=use_llm,
            )
            result = self.previews.preview(request)
            if len(result["text"]) > MAX_RESPONSE_CHARS:
                raise ValueError("RESPONSE_TOO_LARGE: reduce budget_tokens or narrow the canvas selection")
            return result
        raise ValueError(f"unknown or forbidden method: {method}")

    def _get_session_events(self, params: dict[str, Any]) -> dict[str, Any]:
        session = self._check_session(params["session_id"])
        event_id = params.get("event_id")
        text_offset = params.get("text_offset")
        if event_id is not None or text_offset is not None:
            if not event_id or text_offset is None:
                raise ValueError("INVALID_ARGUMENT: event_id and text_offset must be provided together")
            if params.get("cursor") or params.get("around_event_id"):
                raise ValueError("INVALID_ARGUMENT: event text continuation cannot be combined with cursors")
            event = self.store.get_event(str(event_id))
            if not event or event.get("session_id") != session["id"]:
                raise denied("NOT_FOUND: event not found")
            text = str(event.get("content_text") or "")
            offset = int(text_offset)
            if offset < 0 or offset > len(text):
                raise ValueError("INVALID_ARGUMENT: text_offset is outside the event")
            chunk = text[offset:offset + MAX_EVENT_CHARS]
            item = self._public_event(event)
            item["content_text"] = chunk
            next_offset = offset + len(chunk)
            return {"items": [item], "next_cursor": None, "has_more": False, "next_text_offset": next_offset if next_offset < len(text) else None, "warnings": []}
        page = self.store.get_session_events_page(
            session["id"], cursor=params.get("cursor"), limit=params.get("limit", 50), around_event_id=params.get("around_event_id")
        )
        public_items = []
        response_limited = False
        serialized_size = 2048
        for raw_item in page["items"]:
            item = self._public_event(raw_item)
            text = str(item.get("content_text") or "")
            if len(text) > MAX_EVENT_CHARS:
                item["content_text"] = text[:MAX_EVENT_CHARS]
                item["next_text_offset"] = MAX_EVENT_CHARS
                item["truncated"] = True
            item_size = len(json.dumps(item, ensure_ascii=False, default=str)) + 1
            if public_items and serialized_size + item_size > MAX_RESPONSE_CHARS:
                response_limited = True
                break
            public_items.append(item)
            serialized_size += item_size
        if response_limited and public_items:
            last = public_items[-1]
            page["next_cursor"] = self.store._encode_cursor({"kind": "session-events", "session_id": session["id"], "key": list(self.store._event_key(last))})
            page["has_more"] = True
            page["response_limited"] = True
            page["warnings"] = [*(page.get("warnings") or []), "response limited to 256 KiB; continue with next_cursor"]
        page["items"] = public_items
        if page.get("coverage"):
            page["coverage"]["returned_events"] = len(public_items)
        return page

    def _get_handoff(self, params: dict[str, Any]) -> dict[str, Any]:
        handoff_id = params.get("handoff_id")
        task_id = params.get("task_id")
        if bool(handoff_id) == bool(task_id):
            raise ValueError("INVALID_ARGUMENT: provide exactly one of handoff_id or task_id")
        warnings: list[str] = []
        if handoff_id:
            if params.get("kind"):
                raise ValueError("INVALID_ARGUMENT: kind cannot be used with handoff_id")
            handoff = self.store.get_handoff(str(handoff_id))
        else:
            self._check_task(str(task_id))
            handoff, warnings = self.store.latest_handoff(str(task_id), kind=params.get("kind"))
        if not handoff:
            raise denied("NOT_FOUND: handoff not found")
        if handoff.get("task_id"):
            task = self.store.get_task(handoff["task_id"])
            resolved_project_id = (task or {}).get("project_id")
            self._check_project(resolved_project_id)
        else:
            resolved_project_id = handoff.get("project_id")
            if not resolved_project_id:
                raise denied("NOT_FOUND: unattributed handoff is not accessible via MCP")
            self._check_project(resolved_project_id)
        if not self._handoff_sources_allowed(handoff):
            raise denied("NOT_FOUND: handoff sources are outside the configured MCP project scope")
        format = params.get("format", "markdown")
        content = handoff["content_markdown"] if format == "markdown" else json_dumps(handoff["content_json"])
        if len(content) > MAX_RESPONSE_CHARS and params.get("text_offset") is None and params.get("cursor") is None:
            raise ValueError("RESPONSE_TOO_LARGE: use text_offset or cursor to page this handoff")
        content_hash = handoff.get("input", {}).get("content_hash") or hashlib.sha256(content.encode("utf-8")).hexdigest()
        scope_hash = self._scope_hash("get_handoff", handoff["id"], resolved_project_id)
        offset = 0
        expected_hash = params.get("content_hash")
        cursor = params.get("cursor")
        if cursor:
            if params.get("text_offset") is not None:
                raise ValueError("INVALID_ARGUMENT: cursor and text_offset cannot be combined")
            try:
                payload = self.store._decode_cursor(cursor)
            except ValueError as exc:
                raise ValueError("STALE_CURSOR: invalid cursor") from exc
            if payload.get("kind") != "handoff-text" or payload.get("handoff_id") != handoff["id"]:
                raise ValueError("STALE_CURSOR: cursor belongs to a different handoff")
            if payload.get("format") != format:
                raise ValueError("STALE_CURSOR: cursor belongs to a different format")
            if payload.get("scope_hash") != scope_hash:
                raise ValueError("STALE_CURSOR: cursor authorization scope changed")
            expected_hash = payload.get("content_hash") or expected_hash
            offset = int(payload.get("offset") or 0)
        else:
            offset = int(params.get("text_offset") or 0)
        if offset:
            if expected_hash and expected_hash != content_hash:
                raise ValueError("STALE_CURSOR: content_hash does not match the requested handoff")
        chunk_size = 24000
        chunk = content[offset:offset + chunk_size] if offset or len(content) > chunk_size else content
        next_offset = offset + len(chunk)
        next_cursor = None
        if next_offset < len(content):
            next_cursor = self.store._encode_cursor(
                {"kind": "handoff-text", "handoff_id": handoff["id"], "format": format, "offset": next_offset, "content_hash": content_hash, "scope_hash": scope_hash}
            )
        return {
            "id": handoff["id"],
            "task_id": handoff["task_id"],
            "kind": handoff.get("kind"),
            "package_version": handoff.get("package_version"),
            "created_at": handoff.get("created_at"),
            "format": format,
            "content": chunk,
            "content_json": handoff["content_json"] if format == "json" and offset == 0 and len(content) <= chunk_size else None,
            "content_hash": content_hash,
            "next_text_offset": next_offset if next_offset < len(content) else None,
            "next_cursor": next_cursor,
            "warnings": warnings,
        }


def json_dumps(value: Any) -> str:
    import json

    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def create_mcp_server(store: SQLiteStore) -> FastMCP:
    service = MCPReadOnlyServer(store)
    server = FastMCP("agent-memory-hub")

    @server.tool()
    def search_history(query: str, limit: int = 20, project_id: str | None = None) -> list[dict[str, Any]]:
        return service.call("search_history", {"query": query, "limit": limit, "project_id": project_id})

    @server.tool()
    def get_session(session_id: str, include_events: bool = True) -> dict[str, Any] | None:
        return service.call("get_session", {"session_id": session_id, "include_events": include_events})

    @server.tool()
    def get_task_context(task_id: str, use_llm: bool = False) -> dict[str, Any]:
        return service.call("get_task_context", {"task_id": task_id, "use_llm": use_llm})

    @server.tool()
    def list_tasks(status: str | None = None, limit: int = 100, project_id: str | None = None) -> list[dict[str, Any]]:
        return service.call("list_tasks", {"status": status, "limit": limit, "project_id": project_id})

    @server.tool()
    def get_pending_tasks(limit: int = 100, project_id: str | None = None, include_pending: bool = False) -> list[dict[str, Any]]:
        return service.call("get_pending_tasks", {"limit": limit, "project_id": project_id, "include_pending": include_pending})

    @server.tool()
    def search_similar_tasks(query: str, project_id: str | None = None) -> list[dict[str, Any]]:
        return service.call("search_similar_tasks", {"query": query, "project_id": project_id})

    @server.tool()
    def create_handoff(
        task_id: str,
        target_agent: str | None = None,
        source_session_id: str | None = None,
        use_llm: bool = False,
        request_id: str | None = None,
        preview_id: str | None = None,
        input_hash: str | None = None,
        content_hash: str | None = None,
    ) -> dict[str, Any]:
        return service.call(
            "create_handoff",
            {
                "task_id": task_id,
                "target_agent": target_agent,
                "source_session_id": source_session_id,
                "use_llm": use_llm,
                "request_id": request_id,
                "preview_id": preview_id,
                "input_hash": input_hash,
                "content_hash": content_hash,
            },
        )

    @server.tool()
    def get_daily_report(day: str | None = None) -> dict[str, Any]:
        return service.call("get_daily_report", {"day": day})

    @server.tool()
    def get_agent_usage(day: str | None = None) -> dict[str, Any]:
        return service.call("get_agent_usage", {"day": day})

    @server.tool()
    def list_projects(query: str | None = None, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:
        return service.call("list_projects", {"query": query, "limit": limit, "cursor": cursor})

    @server.tool()
    def list_sessions(project_id: str | None = None, task_id: str | None = None, provider: str | None = None, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:
        return service.call("list_sessions", {"project_id": project_id, "task_id": task_id, "provider": provider, "limit": limit, "cursor": cursor})

    @server.tool()
    def get_session_events(
        session_id: str,
        around_event_id: str | None = None,
        limit: int = 50,
        event_id: str | None = None,
        text_offset: int | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        return service.call(
            "get_session_events",
            {"session_id": session_id, "around_event_id": around_event_id, "limit": limit, "event_id": event_id, "text_offset": text_offset, "cursor": cursor},
        )

    @server.tool()
    def get_handoff(
        handoff_id: str | None = None,
        task_id: str | None = None,
        format: str = "markdown",
        kind: str | None = None,
        text_offset: int | None = None,
        content_hash: str | None = None,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        return service.call(
            "get_handoff",
            {"handoff_id": handoff_id, "task_id": task_id, "format": format, "kind": kind, "text_offset": text_offset, "content_hash": content_hash, "cursor": cursor},
        )

    @server.tool()
    def search_memories(project_id: str, query: str | None = None, task_id: str | None = None, kind: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        return service.call("search_memories", {"project_id": project_id, "query": query, "task_id": task_id, "kind": kind, "limit": limit})

    @server.tool()
    def search_memories_page(project_id: str, query: str | None = None, task_id: str | None = None, kind: str | None = None, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:
        return service.call("search_memories_page", {"project_id": project_id, "query": query, "task_id": task_id, "kind": kind, "limit": limit, "cursor": cursor})

    @server.tool()
    def get_memory(memory_id: str, revision: int | None = None) -> dict[str, Any]:
        return service.call("get_memory", {"memory_id": memory_id, "revision": revision})

    @server.tool()
    def list_canvases(task_id: str | None = None, project_id: str | None = None, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:
        return service.call("list_canvases", {"task_id": task_id, "project_id": project_id, "limit": limit, "cursor": cursor})

    @server.tool()
    def get_canvas(canvas_id: str, revision: int | None = None, output_node_id: str | None = None) -> dict[str, Any]:
        return service.call("get_canvas", {"canvas_id": canvas_id, "revision": revision, "output_node_id": output_node_id})

    @server.tool()
    def preview_context(
        task_id: str | None = None,
        canvas_id: str | None = None,
        canvas_revision: int | None = None,
        output_node_id: str | None = None,
        target_agent: str | None = None,
        model: str | None = None,
        purpose: str = "continue",
        budget_tokens: int = 8000,
        strict: bool = False,
        use_llm: bool = False,
    ) -> dict[str, Any]:
        return service.call(
            "preview_context",
            {
                "task_id": task_id,
                "canvas_id": canvas_id,
                "canvas_revision": canvas_revision,
                "output_node_id": output_node_id,
                "target_agent": target_agent,
                "model": model,
                "purpose": purpose,
                "budget_tokens": budget_tokens,
                "strict": strict,
                "use_llm": use_llm,
            },
        )

    return server


def main() -> int:
    store = SQLiteStore(resolve_db_path())
    try:
        create_mcp_server(store).run()
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
