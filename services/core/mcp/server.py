from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from mcp.server.fastmcp import FastMCP

from services.core.canvas_engine.engine import CanvasEngine
from services.core.context_engine.engine import ContextEngine
from services.core.context_engine.preview import ContextError, ContextPreviewService
from services.core.database.store import SQLiteStore, resolve_db_path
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
        if os.environ.get("AMH_OPENCODE_ENABLED", "1").lower() in {"0", "false", "no", "off"}:
            return False
        if not self.policy.get("remote_allowed"):
            return False
        policies = self.store.get_setting("project_policies", {}) or {}
        project_policy = policies.get(task.get("project_id"), {}) if isinstance(policies, dict) else {}
        return bool(project_policy.get("allow_remote"))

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
        if method == "search_history":
            limit = params.get("limit", 20)
            events = self.store.search_events(params["query"], max(1, min(limit * 2, 100)))
            events = self._filter_events_by_project(events)
            if params.get("project_id"):
                self._check_project(params["project_id"])
                events = [event for event in events if (self.store.get_session(event.get("session_id")) or {}).get("project_id") == params["project_id"]]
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
            self._check_task(params["task_id"])
            use_llm = params.get("use_llm", False)
            task = self._check_task(params["task_id"])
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
            use_llm = params.get("use_llm", False)
            if use_llm and not self._remote_allowed_for_task(task):
                raise PermissionError("REMOTE_DISABLED: remote model access is disabled for this MCP instance or project")
            request_id = params.get("request_id")
            if params.get("preview_id"):
                preview_task_id = self.previews.cached_task_id(str(params["preview_id"]))
                if preview_task_id != params["task_id"]:
                    raise ValueError("INVALID_ARGUMENT: preview_id is missing, expired, or belongs to a different task")
                return self.previews.commit(params["preview_id"], params.get("input_hash"), params.get("content_hash"), request_id)
            if request_id:
                input_hash = str(params.get("input_hash") or f"legacy:{task['id']}:{params.get('target_agent')}:{params.get('source_session_id')}:{bool(use_llm)}")
                existing = self.store.get_request_key("mcp-create-handoff", request_id)
                if existing:
                    if existing["input_hash"] != input_hash:
                        raise ValueError("REVISION_CONFLICT: request_id was already used with different input")
                    handoff = self.store.get_handoff(str(existing.get("result_id")))
                    if handoff:
                        return handoff
            record = self.context.create_handoff(
                params["task_id"], params.get("target_agent"), params.get("source_session_id"), use_llm=use_llm
            )
            result = {"id": record.id, "content_json": record.content_json, "content_markdown": record.content_markdown}
            if request_id:
                self.store.save_request_key("mcp-create-handoff", request_id, input_hash, record.id)
            return result
        if method == "get_daily_report":
            if self.policy.get("project_ids") is not None:
                raise PermissionError("REMOTE_DISABLED: project-restricted MCP policy cannot safely aggregate daily reports")
            return self.reports.daily_report(params.get("day"))
        if method == "get_agent_usage":
            if self.policy.get("project_ids") is not None:
                raise PermissionError("REMOTE_DISABLED: project-restricted MCP policy cannot safely aggregate usage")
            return self.store.usage_summary(params.get("day"))
        if method == "list_projects":
            rows = self.store.list_projects_detailed(query=params.get("query"), limit=params.get("limit", 20))
            rows = [row for row in rows if self._project_allowed(row.get("id"))]
            return {
                "items": [
                    {
                        "id": row["id"],
                        "name": row.get("name"),
                        "last_activity_at": row.get("last_activity_at"),
                        "last_sync_at": row.get("last_sync_at"),
                        "session_count": row.get("session_count"),
                    }
                    for row in rows
                ],
                "next_cursor": None,
                "has_more": False,
                "warnings": [],
            }
        if method == "list_sessions":
            project_id = params.get("project_id")
            if project_id:
                self._check_project(project_id)
            rows = self.store.list_sessions(provider=params.get("provider"), project_id=project_id, task_id=params.get("task_id"), limit=500)
            rows = [row for row in rows if self._project_allowed(row.get("project_id"))]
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
            scope_hash = hashlib.sha256(json_dumps({
                "project_id": project_id,
                "task_id": params.get("task_id"),
                "provider": params.get("provider"),
                "allowed": self.policy.get("project_ids"),
            }).encode("utf-8")).hexdigest()
            return self._page(summaries, kind="mcp-sessions", limit=params.get("limit", 20), cursor=params.get("cursor"), extra={"scope_hash": scope_hash})
        if method == "get_session_events":
            return self._get_session_events(params)
        if method == "get_handoff":
            return self._get_handoff(params)
        if method == "search_memories":
            self._check_project(params["project_id"])
            return self.memories.search_memories(
                project_id=params["project_id"], query=params.get("query"), task_id=params.get("task_id"), kind=params.get("kind"), limit=params.get("limit", 20)
            )
        if method == "get_memory":
            memory = self.memories.get_memory(params["memory_id"], revision=params.get("revision"))
            if not memory:
                raise denied("NOT_FOUND: memory not found")
            if memory["scope"] == "project":
                self._check_project(memory["scope_id"])
            elif memory["scope"] == "task":
                self._check_task(memory["scope_id"])
            if params.get("revision") and int(params["revision"]) < int(memory["current_revision"]):
                return {"stale": True, "replacement_id": memory["id"], "current_revision": memory["current_revision"], "state": memory["state"]}
            return memory
        if method == "list_canvases":
            self._check_task(params["task_id"])
            rows = self.canvases.list_canvases(params["task_id"], limit=params.get("limit", 20))
            return {
                "items": [
                    {"id": row["id"], "title": row["title"], "current_revision": row["current_revision"], "outputs": row.get("outputs") or []}
                    for row in rows
                ],
                "next_cursor": None,
                "has_more": False,
                "warnings": [],
            }
        if method == "get_canvas":
            canvas = self.canvases.get_canvas(params["canvas_id"], revision=params.get("revision"))
            if not canvas:
                raise denied("NOT_FOUND: canvas not found")
            self._check_task(canvas["task_id"])
            graph = canvas.get("graph") or {}
            nodes = []
            for node in graph.get("nodes", []):
                data = dict(node.get("data") or {})
                data.pop("text", None)
                nodes.append({**node, "data": data})
            return {
                "id": canvas["id"],
                "task_id": canvas["task_id"],
                "title": canvas["title"],
                "revision": canvas["revision"],
                "nodes": nodes,
                "edges": graph.get("edges") or [],
                "validation": canvas.get("validation"),
                "output_node_id": params.get("output_node_id"),
            }
        if method == "preview_context":
            self._check_task(params["task_id"])
            from packages.contracts.contexts import ContextPreviewRequest

            request = ContextPreviewRequest(
                task_id=params["task_id"],
                canvas_id=params.get("canvas_id"),
                canvas_revision=params.get("canvas_revision"),
                output_node_id=params.get("output_node_id"),
                target_agent=params.get("target_agent"),
                purpose=params.get("purpose", "continue"),
                budget_tokens=params.get("budget_tokens", 8000),
                strict=params.get("strict", False),
                use_llm=False,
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
        task = self.store.get_task(handoff["task_id"])
        self._check_project((task or {}).get("project_id"))
        format = params.get("format", "markdown")
        content = handoff["content_markdown"] if format == "markdown" else json_dumps(handoff["content_json"])
        if len(content) > MAX_RESPONSE_CHARS and params.get("text_offset") is None:
            raise ValueError("RESPONSE_TOO_LARGE: use text_offset to page this handoff")
        offset = int(params.get("text_offset") or 0)
        if offset:
            expected_hash = params.get("content_hash")
            actual_hash = handoff.get("input", {}).get("content_hash") or hashlib.sha256(content.encode("utf-8")).hexdigest()
            if expected_hash and expected_hash != actual_hash:
                raise ValueError("STALE_CURSOR: content_hash does not match the requested handoff")
        chunk_size = 24000
        chunk = content[offset:offset + chunk_size] if offset or len(content) > chunk_size else content
        next_offset = offset + len(chunk)
        return {
            "id": handoff["id"],
            "task_id": handoff["task_id"],
            "kind": handoff.get("kind"),
            "package_version": handoff.get("package_version"),
            "created_at": handoff.get("created_at"),
            "format": format,
            "content": chunk,
            "content_json": handoff["content_json"] if format == "json" and len(content) <= chunk_size else None,
            "content_hash": handoff.get("input", {}).get("content_hash") or hashlib.sha256(content.encode("utf-8")).hexdigest(),
            "next_text_offset": next_offset if next_offset < len(content) else None,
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
    def list_projects(query: str | None = None, limit: int = 20) -> dict[str, Any]:
        return service.call("list_projects", {"query": query, "limit": limit})

    @server.tool()
    def list_sessions(project_id: str, task_id: str | None = None, provider: str | None = None, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:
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
    ) -> dict[str, Any]:
        return service.call(
            "get_handoff",
            {"handoff_id": handoff_id, "task_id": task_id, "format": format, "kind": kind, "text_offset": text_offset, "content_hash": content_hash},
        )

    @server.tool()
    def search_memories(project_id: str, query: str | None = None, task_id: str | None = None, kind: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        return service.call("search_memories", {"project_id": project_id, "query": query, "task_id": task_id, "kind": kind, "limit": limit})

    @server.tool()
    def get_memory(memory_id: str, revision: int | None = None) -> dict[str, Any]:
        return service.call("get_memory", {"memory_id": memory_id, "revision": revision})

    @server.tool()
    def list_canvases(task_id: str, limit: int = 20) -> dict[str, Any]:
        return service.call("list_canvases", {"task_id": task_id, "limit": limit})

    @server.tool()
    def get_canvas(canvas_id: str, revision: int | None = None, output_node_id: str | None = None) -> dict[str, Any]:
        return service.call("get_canvas", {"canvas_id": canvas_id, "revision": revision, "output_node_id": output_node_id})

    @server.tool()
    def preview_context(
        task_id: str,
        canvas_id: str | None = None,
        canvas_revision: int | None = None,
        output_node_id: str | None = None,
        target_agent: str | None = None,
        purpose: str = "continue",
        budget_tokens: int = 8000,
        strict: bool = False,
    ) -> dict[str, Any]:
        return service.call(
            "preview_context",
            {
                "task_id": task_id,
                "canvas_id": canvas_id,
                "canvas_revision": canvas_revision,
                "output_node_id": output_node_id,
                "target_agent": target_agent,
                "purpose": purpose,
                "budget_tokens": budget_tokens,
                "strict": strict,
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
