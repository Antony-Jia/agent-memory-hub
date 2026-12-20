from __future__ import annotations

import asyncio
import difflib
import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from packages.contracts.canvases import CanvasAssociationRequest, CanvasGraph, CanvasSaveRequest
from packages.contracts.contexts import ContextCommitRequest, ContextPreviewRequest
from packages.contracts.events import utcnow
from packages.contracts.memories import MemoryReviewRequest, MemoryRunRequest
from packages.contracts.tags import TagCreateRequest, TagReviewRequest, TagSuggestRequest
from packages.contracts.tasks import Task
from services.core.canvas_engine.engine import CanvasEngine, CanvasError, stable_hash
from services.core.collector.service import CollectorService
from services.core.collector.watcher import SourceWatcher
from services.core.context_engine.engine import ContextEngine
from services.core.context_engine.preview import ContextError, ContextPreviewService
from services.core.database.store import SQLiteStore, resolve_db_path
from services.core.intelligence.branches import build_branch_tree
from services.core.logging_config import configure_logging
from services.core.llm import OpenCodeError
from services.core.llm.policy import remote_denial, remote_denial_for_scope
from services.core.memory_engine.engine import MemoryEngine
from services.core.report_engine.engine import ReportEngine
from services.core.tag_engine.service import TagError, TagService
from services.core.task_engine.engine import TaskEngine

from .compression import Compression, Execution, Selection, Snapshot
from .security import load_or_create_instance_id, load_or_create_token

logger = logging.getLogger(__name__)


async def start_background_collection(app: FastAPI, collector: CollectorService) -> None:
    if os.environ.get("AMH_DISABLE_WATCHERS", "").lower() in {"1", "true", "yes"}:
        return
    watcher = SourceWatcher(collector)
    app.state.watcher = watcher
    app.state.background_tasks = []

    async def guarded_watch(source_id: str) -> None:
        try:
            await watcher.watch_source(source_id)
        except Exception:
            logger.exception("source watcher stopped unexpectedly: %s", source_id)

    app.state.watched_source_ids = set()

    async def ensure_source_watchers() -> list[dict[str, Any]]:
        sources = await asyncio.to_thread(collector.discover_sources)
        for source in sources:
            source_id = source["id"]
            if source.get("enabled", True) and source_id not in app.state.watched_source_ids:
                app.state.watched_source_ids.add(source_id)
                app.state.background_tasks.append(asyncio.create_task(guarded_watch(source_id)))
        return sources

    async def periodic_reconciliation() -> None:
        while True:
            await asyncio.sleep(60)
            try:
                sources = await ensure_source_watchers()

                def reconcile() -> None:
                    for source in sources:
                        if source.get("enabled", True):
                            collector.sync_source(source["id"])
                    ContextEngine(app.state.store).create_periodic_checkpoints()
                    previews_service = getattr(app.state, "previews", None)
                    if previews_service is not None:
                        previews_service.prune_cache()

                await asyncio.to_thread(reconcile)
            except Exception:
                logger.exception("periodic reconciliation failed")

    await ensure_source_watchers()
    app.state.background_tasks.append(asyncio.create_task(periodic_reconciliation()))


async def stop_background_collection(app: FastAPI) -> None:
    watcher = getattr(app.state, "watcher", None)
    if watcher:
        watcher.stop()
    tasks = getattr(app.state, "background_tasks", [])
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


class CreateTaskRequest(BaseModel):
    title: str
    objective: str | None = None
    project_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class LinkTaskSessionRequest(BaseModel):
    session_id: str
    relation_type: str = "participant"
    confidence: float = 1.0


class HandoffRequest(BaseModel):
    target_agent: str | None = None
    source_session_id: str | None = None
    export: bool = False
    use_llm: bool | None = None
    request_id: str | None = None
    canvas_id: str | None = None
    canvas_revision: int | None = None
    output_node_id: str | None = None
    preview_id: str | None = None
    input_hash: str | None = None
    content_hash: str | None = None
    budget_tokens: int = 8000
    strict: bool = False


class MergeTasksRequest(BaseModel):
    source_task_ids: list[str]


class SplitTaskRequest(BaseModel):
    session_ids: list[str]
    new_title: str


class UpdateSourceRequest(BaseModel):
    enabled: bool


class UpdateTaskRequest(BaseModel):
    status: str | None = None
    title: str | None = None
    objective: str | None = None
    project_id: str | None = None
    priority: int | None = None
    metadata: dict[str, Any] | None = None


class CandidateReviewRequest(BaseModel):
    action: str


class MemoryCreateRequest(BaseModel):
    scope: str
    scope_id: str
    kind: str
    subject: str
    content: str
    reason: str | None = None
    applies_when: str | None = None
    future_effect: str | None = None
    rationale: str | None = None
    supersedes_candidate: str | None = None
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    expires_at: str | None = None
    request_id: str | None = None


class MemoryPatchRequest(BaseModel):
    content: str | None = None
    reason: str | None = None
    applies_when: str | None = None
    future_effect: str | None = None
    rationale: str | None = None
    supersedes_candidate: str | None = None
    scope: str | None = None
    scope_id: str | None = None
    kind: str | None = None
    subject: str | None = None
    expires_at: str | None = None
    evidence: list[dict[str, Any]] | None = None


class CanvasCreateRequest(BaseModel):
    task_id: str | None = None
    project_id: str | None = None
    title: str = "未命名画布"
    graph: CanvasGraph | None = None


class CanvasPreviewRequest(BaseModel):
    revision: int
    output_node_id: str


def error_response(exc: Exception) -> HTTPException:
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail=str(exc).strip("'"))
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    code = getattr(exc, "code", None) or (str(exc).split(":", 1)[0] if ":" in str(exc) else "INVALID_ARGUMENT")
    detail = str(exc)
    status = 422
    if code in {"STALE_CURSOR", "STALE_PREVIEW", "REVISION_CONFLICT", "UNRESOLVED_CONFLICT", "SOURCE_CHANGED", "REQUEST_IN_FLIGHT", "STALE_SELECTION", "SELECTION_CHANGED", "INVALID_REFS_ON_ASSOCIATION"}:
        status = 409
    elif code == "RESPONSE_TOO_LARGE":
        status = 413
    elif code in {"REMOTE_DISABLED", "WRITE_DISABLED"}:
        status = 403
    elif code == "STORE_BUSY":
        status = 503
    elif isinstance(exc, (CanvasError, ContextError, TagError, ValueError)):
        status = 422 if code not in {"REVISION_CONFLICT"} else 409
    return HTTPException(status_code=status, detail={"code": code, "message": detail, "details": getattr(exc, "details", {})})


def create_app(
    store: SQLiteStore | None = None,
    *,
    auth_enabled: bool | None = None,
) -> FastAPI:
    store = store or SQLiteStore(resolve_db_path())
    collector = CollectorService(store)
    reports = ReportEngine(store)
    context = ContextEngine(store)
    tasks = TaskEngine(store)
    memories = MemoryEngine(store, llm=context.llm)
    canvases = CanvasEngine(store)
    previews = ContextPreviewService(store)
    tags = TagService(store, llm=context.llm)
    # Orphaned async work from a previous process must not stay queued/running
    # forever, and in-flight idempotency reservations die with the process.
    with store._lock, store.conn:
        now = utcnow().isoformat()
        store.conn.execute(
            "UPDATE memory_runs SET status='failed', error='interrupted by service restart', updated_at=?, completed_at=? WHERE status IN ('queued','running')",
            (now, now),
        )
        store.conn.execute("DELETE FROM request_keys WHERE result_id IS NULL")
    if auth_enabled is None:
        auth_enabled = os.environ.get("AMH_AUTH_DISABLED", "").lower() not in {"1", "true", "yes"}
    token = load_or_create_token() if auth_enabled else None

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await start_background_collection(app, collector)
        try:
            yield
        finally:
            try:
                await asyncio.to_thread(memories.shutdown)
            finally:
                await stop_background_collection(app)

    app = FastAPI(title="Agent Memory Hub", version="0.5.0", lifespan=lifespan)
    app.state.store = store
    app.state.collector = collector
    app.state.context_engine = context
    app.state.memory_engine = memories
    app.state.canvas_engine = canvases
    app.state.context_previews = previews
    app.state.previews = previews
    app.state.tag_service = tags

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:1420", "http://127.0.0.1:1420", "tauri://localhost"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    async def authenticate(request: Request) -> None:
        if not auth_enabled:
            return
        supplied = request.headers.get("x-amh-token")
        if supplied != token:
            raise HTTPException(status_code=401, detail="invalid or missing local API token")

    def remote_allowed(
        task: dict[str, Any],
        *,
        instance_allowed: bool | None = None,
        source_project_ids: Any = (),
    ) -> bool:
        return remote_denial(store, task, instance_allowed=instance_allowed, source_project_ids=source_project_ids) is None

    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "service": "agent-memory-hub", "version": "0.5.0", "protocol_version": "v1", "schema_version": store.schema_version(), "instance_id": load_or_create_instance_id()}

    @app.get("/api/v1/dashboard", dependencies=[Depends(authenticate)])
    def dashboard() -> dict[str, Any]:
        return store.dashboard_stats()

    @app.get("/api/v1/sources", dependencies=[Depends(authenticate)])
    def list_sources() -> list[dict[str, Any]]:
        return store.list_sources()

    @app.post("/api/v1/sources/discover", dependencies=[Depends(authenticate)])
    def discover_sources() -> list[dict[str, Any]]:
        return collector.discover_sources()

    @app.get("/api/v1/sources/status", dependencies=[Depends(authenticate)])
    def source_status() -> list[dict[str, Any]]:
        rows = store.list_sources()
        error_counts = store.parse_error_counts()
        event_counts = store.source_event_counts()
        parser_versions = store.parser_versions()
        for row in rows:
            row["parse_error_count"] = error_counts.get(row["id"], 0)
            row["event_count"] = event_counts.get(row["id"], 0)
            adapter = collector.adapters.get(row.get("provider"))
            row["parser_version"] = parser_versions.get(row["id"]) or getattr(adapter, "parser_version", None)
            row["healthy"] = row.get("status") in {"ok", "discovered"} and row["parse_error_count"] == 0
        return rows

    @app.patch("/api/v1/sources/{source_id}", dependencies=[Depends(authenticate)])
    def update_source(source_id: str, body: UpdateSourceRequest) -> dict[str, Any]:
        if not store.get_source(source_id):
            raise HTTPException(status_code=404, detail="source not found")
        store.set_source_enabled(source_id, body.enabled)
        return store.get_source(source_id) or {}

    @app.post("/api/v1/sources/{source_id}/sync", dependencies=[Depends(authenticate)])
    def sync_source(source_id: str) -> dict[str, Any]:
        try:
            return collector.sync_source(source_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.post("/api/v1/sync", dependencies=[Depends(authenticate)])
    def sync_all() -> dict[str, Any]:
        return collector.sync_all()

    @app.get("/api/v1/sessions", dependencies=[Depends(authenticate)])
    def list_sessions(
        provider: str | None = None,
        project_id: str | None = None,
        task_id: str | None = None,
        day: str | None = None,
        event_type: str | None = None,
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        return store.list_sessions(
            provider=provider,
            project_id=project_id,
            task_id=task_id,
            day=day,
            event_type=event_type,
            limit=limit,
            offset=offset,
        )

    @app.get("/api/v1/sessions/{session_id}", dependencies=[Depends(authenticate)])
    def get_session(session_id: str, include_events: bool = True, event_limit: int = Query(200, ge=1, le=100)) -> dict[str, Any]:
        session = store.get_session(session_id)
        if not session:
            raise HTTPException(status_code=404, detail="session not found")
        if include_events:
            page = store.get_session_events_page(session_id, limit=event_limit)
            session["events"] = page["items"]
            session["has_more"] = page["has_more"]
            session["next_cursor"] = page["next_cursor"]
            session["coverage"] = page["coverage"]
        session["artifacts"] = store.list_artifacts(session_id=session_id)
        session["usage"] = store.session_usage(session_id)
        return session

    @app.get("/api/v1/sessions/{session_id}/events", dependencies=[Depends(authenticate)])
    def get_session_events(
        session_id: str,
        cursor: str | None = None,
        limit: int = Query(50, ge=1, le=100),
        around_event_id: str | None = None,
    ) -> dict[str, Any]:
        if not store.get_session(session_id):
            raise HTTPException(status_code=404, detail="session not found")
        try:
            return store.get_session_events_page(session_id, cursor=cursor, limit=limit, around_event_id=around_event_id)
        except (ValueError, KeyError) as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/sessions/{session_id}/sync-transcript", dependencies=[Depends(authenticate)])
    def sync_transcript(session_id: str) -> dict[str, int]:
        try:
            return collector.sync_transcript_for_session(session_id)
        except (KeyError, ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/v1/sessions/{session_id}/branches", dependencies=[Depends(authenticate)])
    def session_branches(session_id: str) -> dict[str, Any]:
        if not store.get_session(session_id):
            raise HTTPException(status_code=404, detail="session not found")
        events, coverage = store.materialize_session_events(session_id)
        result = build_branch_tree(events)
        result["coverage"] = coverage
        result["nodes"] = [{key: value for key, value in node.items() if key != "children"} | {"children": node["children"]} for node in result["nodes"]]
        return result

    @app.get("/api/v1/events", dependencies=[Depends(authenticate)])
    def list_events(
        session_id: str | None = None,
        event_type: str | None = None,
        tool_name: str | None = None,
        provider: str | None = None,
        project_id: str | None = None,
        task_id: str | None = None,
        day: str | None = None,
        limit: int = Query(200, ge=1, le=1000),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        return store.list_events(
            session_id=session_id,
            event_type=event_type,
            tool_name=tool_name,
            provider=provider,
            project_id=project_id,
            task_id=task_id,
            day=day,
            limit=limit,
            offset=offset,
        )

    @app.get("/api/v1/search", dependencies=[Depends(authenticate)])
    def search(q: str = Query(..., min_length=1), limit: int = Query(100, ge=1, le=500), project_id: str | None = None) -> dict[str, Any]:
        results = store.search_events(q, limit=limit * 2 if project_id else limit)
        if project_id:
            filtered = []
            for event in results:
                session = store.get_session(event["session_id"])
                if session and session.get("project_id") == project_id:
                    filtered.append(event)
                if len(filtered) >= limit:
                    break
            results = filtered
        else:
            results = results[:limit]
        return {"query": q, "results": results}

    compression = Compression(store, context.llm)

    @app.post("/api/v1/compression/preview", dependencies=[Depends(authenticate)])
    def preview_compression(body: Selection):
        try:
            return compression.prepare(body)
        except (KeyError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/compression/run", dependencies=[Depends(authenticate)])
    def run_compression(body: Execution):
        try:
            return compression.execute(body)
        except (KeyError, ValueError, PermissionError) as exc:
            raise error_response(exc) from exc
        except OpenCodeError as exc:
            raise HTTPException(502, "模型调用失败或未返回有效正文，请检查配置并重试") from exc

    @app.get("/api/v1/compression/copies", dependencies=[Depends(authenticate)])
    def list_copies():
        return compression.history()

    @app.get("/api/v1/compression/copies/{key}", dependencies=[Depends(authenticate)])
    def read_copy(key: str):
        try:
            return compression.history(key)
        except KeyError as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/compression/copies", dependencies=[Depends(authenticate)], status_code=201)
    def save_copy(body: Snapshot):
        try:
            return {"id": compression.save(body)}
        except ValueError as exc:
            raise error_response(exc) from exc

    @app.get("/api/v1/llm/status", dependencies=[Depends(authenticate)])
    def llm_status() -> dict[str, Any]:
        return context.llm_status()

    @app.post("/api/v1/llm/validate", dependencies=[Depends(authenticate)])
    def validate_llm() -> dict[str, Any]:
        if not context.llm:
            raise HTTPException(status_code=400, detail="OpenCode is not configured")
        try:
            models = context.llm.validate()
        except OpenCodeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            **context.llm_status(),
            "ok": True,
            "model_available": context.llm.config.model in models,
            "models": models,
        }

    @app.get("/api/v1/parse-errors", dependencies=[Depends(authenticate)])
    def list_parse_errors(source_id: str | None = None, limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
        return store.list_parse_errors(source_id=source_id, limit=limit)

    @app.get("/api/v1/artifacts", dependencies=[Depends(authenticate)])
    def list_artifacts(
        session_id: str | None = None,
        task_id: str | None = None,
        limit: int = Query(200, ge=1, le=1000),
    ) -> list[dict[str, Any]]:
        return store.list_artifacts(session_id=session_id, task_id=task_id, limit=limit)

    @app.get("/api/v1/projects", dependencies=[Depends(authenticate)])
    def list_projects(query: str | None = None, limit: int = Query(100, ge=1, le=500)) -> list[dict[str, Any]]:
        return store.list_projects_detailed(query=query, limit=limit)

    @app.get("/api/v1/tasks", dependencies=[Depends(authenticate)])
    def list_tasks(
        status: str | None = None, project_id: str | None = None,
        limit: int = Query(100, ge=1, le=500), include_tags: bool = False,
    ) -> list[dict[str, Any]]:
        rows = store.list_tasks(status=status, project_id=project_id, limit=limit)
        if include_tags:
            bindings = tags.list_object_tags_batch("task", [row["id"] for row in rows])
            for row in rows:
                row["tags"] = bindings[row["id"]]
        return rows

    @app.post("/api/v1/tasks", dependencies=[Depends(authenticate)])
    def create_task(body: CreateTaskRequest) -> dict[str, Any]:
        task_id = store.create_task(
            Task(title=body.title, objective=body.objective, project_id=body.project_id, metadata=body.metadata)
        )
        tags.index_object("task", task_id)
        return store.get_task(task_id) or {"id": task_id}

    @app.get("/api/v1/tasks/{task_id}", dependencies=[Depends(authenticate)])
    def get_task(task_id: str) -> dict[str, Any]:
        task = store.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="task not found")
        return task

    @app.patch("/api/v1/tasks/{task_id}", dependencies=[Depends(authenticate)])
    def update_task(task_id: str, body: UpdateTaskRequest) -> dict[str, Any]:
        before = store.get_task(task_id)
        if not before:
            raise HTTPException(status_code=404, detail="task not found")
        try:
            fields = body.model_dump(exclude_unset=True)
            store.update_task_fields(task_id, **fields)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        updated = store.get_task(task_id) or {}
        if ("title" in fields and fields["title"] != before.get("title")) or (
            "objective" in fields and fields["objective"] != before.get("objective")
        ):
            tags.mark_stale_model_bindings("task", task_id, str(updated.get("updated_at") or updated.get("created_at") or "1"))
        tags.index_object("task", task_id)
        return updated

    @app.post("/api/v1/tasks/{task_id}/sessions", dependencies=[Depends(authenticate)])
    def link_session(task_id: str, body: LinkTaskSessionRequest) -> dict[str, str]:
        if not store.get_task(task_id):
            raise HTTPException(status_code=404, detail="task not found")
        if not store.get_session(body.session_id):
            raise HTTPException(status_code=404, detail="session not found")
        store.link_task_session(task_id, body.session_id, body.relation_type, body.confidence)
        store.set_task_candidate_review(task_id, body.session_id, "link")
        return {"status": "linked"}

    @app.post("/api/v1/tasks/{task_id}/merge", dependencies=[Depends(authenticate)])
    def merge_tasks(task_id: str, body: MergeTasksRequest) -> dict[str, Any]:
        if not store.get_task(task_id):
            raise HTTPException(status_code=404, detail="target task not found")
        store.merge_tasks(task_id, body.source_task_ids)
        for src_id in body.source_task_ids:
            if src_id != task_id:
                tags.cleanup_object_bindings("task", src_id)
        tags.index_object("task", task_id)
        return store.get_task(task_id) or {"id": task_id}

    @app.post("/api/v1/tasks/{task_id}/split", dependencies=[Depends(authenticate)])
    def split_task(task_id: str, body: SplitTaskRequest) -> dict[str, Any]:
        if not store.get_task(task_id):
            raise HTTPException(status_code=404, detail="task not found")
        new_task_id = store.split_task(task_id, body.session_ids, body.new_title)
        tags.index_object("task", new_task_id)
        return store.get_task(new_task_id) or {"id": new_task_id}

    @app.get("/api/v1/tasks/{task_id}/candidates", dependencies=[Depends(authenticate)])
    def task_candidates(task_id: str, limit: int = Query(20, ge=1, le=100), cursor: str | None = None) -> dict[str, Any]:
        try:
            return tasks.candidates_for_task(task_id, limit=limit, cursor=cursor)
        except (KeyError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.put("/api/v1/tasks/{task_id}/candidates/{session_id}", dependencies=[Depends(authenticate)])
    def review_task_candidate(task_id: str, session_id: str, body: CandidateReviewRequest) -> dict[str, Any]:
        if not store.get_task(task_id):
            raise HTTPException(status_code=404, detail="task not found")
        if not store.get_session(session_id):
            raise HTTPException(status_code=404, detail="session not found")
        try:
            return tasks.review_candidate(task_id, session_id, body.action)
        except ValueError as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/tasks/{task_id}/handoff", dependencies=[Depends(authenticate)])
    def create_handoff(task_id: str, body: HandoffRequest | None = None) -> dict[str, Any]:
        body = body or HandoffRequest()
        # External requests default to local processing; legacy clients that
        # send null are normalized to the same explicit false.
        use_llm = bool(body.use_llm)
        operation_input = ""
        try:
            task = store.get_task(task_id)
            if not task:
                raise KeyError("task not found")
            if use_llm and not remote_allowed(task):
                raise PermissionError("REMOTE_DISABLED: remote handoff generation is not allowed for this project or client")
            if body.request_id:
                operation_input = stable_hash({"task_id": task_id, **body.model_dump(mode="json", exclude={"request_id"})})
                existing = store.get_request_key("create-handoff", body.request_id)
                if existing:
                    if existing["input_hash"] != operation_input:
                        raise ValueError("REVISION_CONFLICT: request_id was already used with different input")
                    if not existing.get("result_id"):
                        raise ValueError("REQUEST_IN_FLIGHT: request_id is already being processed")
                    existing_handoff = store.get_handoff(str(existing["result_id"]))
                    if existing_handoff:
                        return existing_handoff
            request_kwargs = (
                {"request_operation": "create-handoff", "request_id": body.request_id, "request_input_hash": operation_input}
                if body.request_id
                else {}
            )
            if body.preview_id:
                preview_task_id = previews.cached_task_id(str(body.preview_id))
                if preview_task_id != task_id:
                    raise ContextError("INVALID_ARGUMENT", "preview_id is missing, expired, or belongs to a different task")
                handoff = previews.commit(
                    str(body.preview_id),
                    str(body.input_hash),
                    str(body.content_hash),
                    **request_kwargs,
                )
            elif body.canvas_id:
                preview_request = ContextPreviewRequest(
                    task_id=task_id,
                    canvas_id=body.canvas_id,
                    canvas_revision=body.canvas_revision,
                    output_node_id=body.output_node_id,
                    target_agent=body.target_agent,
                    budget_tokens=body.budget_tokens,
                    strict=body.strict,
                    use_llm=use_llm,
                )
                preview = previews.preview(preview_request)
                handoff = previews.commit(
                    preview["preview_id"],
                    preview["input_hash"],
                    preview["content_hash"],
                    **request_kwargs,
                )
            else:
                record = context.create_handoff(
                    task_id,
                    body.target_agent,
                    body.source_session_id,
                    use_llm=use_llm,
                    **request_kwargs,
                )
                handoff = store.get_handoff(str(record.id)) or {}
            if body.export:
                handoff["exports"] = context.export_handoff(handoff)
            return handoff
        except (KeyError, PermissionError, ValueError, CanvasError, ContextError) as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/handoffs/shutdown-checkpoint", dependencies=[Depends(authenticate)])
    def shutdown_checkpoint() -> dict[str, Any]:
        records = context.create_shutdown_checkpoints()
        return {"created": len(records), "handoff_ids": [record.id for record in records]}

    @app.get("/api/v1/handoffs", dependencies=[Depends(authenticate)])
    def list_handoffs(
        task_id: str | None = None,
        canvas_id: str | None = None,
        project_id: str | None = None,
        kind: str | None = None,
        output_node_id: str | None = None,
        limit: int = Query(100, ge=1, le=500),
    ) -> list[dict[str, Any]]:
        return store.list_handoffs(
            task_id=task_id,
            canvas_id=canvas_id,
            project_id=project_id,
            kind=kind,
            output_node_id=output_node_id,
            limit=limit,
        )

    @app.get("/api/v1/handoffs/compare", dependencies=[Depends(authenticate)])
    def compare_handoffs(a: str, b: str) -> dict[str, Any]:
        left = store.get_handoff(a)
        right = store.get_handoff(b)
        if not left or not right:
            raise HTTPException(status_code=404, detail="handoff not found")
        diff = "\n".join(
            difflib.unified_diff(
                left["content_markdown"].splitlines(),
                right["content_markdown"].splitlines(),
                fromfile=a,
                tofile=b,
                lineterm="",
            )
        )
        def section_diff(key: str) -> dict[str, Any]:
            la = left["content_json"].get(key) or []
            lb = right["content_json"].get(key) or []
            return {"added": [item for item in lb if item not in la], "removed": [item for item in la if item not in lb]}
        def source_ids(handoff: dict[str, Any]) -> list[str]:
            return [str(item.get("session_id") or item.get("source_session_id")) for item in handoff["content_json"].get("source_sessions") or []]
        la_sources = source_ids(left)
        lb_sources = source_ids(right)
        return {
            "a": a,
            "b": b,
            "diff": diff,
            "decisions": section_diff("decisions"),
            "constraints": section_diff("constraints"),
            "completed": section_diff("completed"),
            "failed_attempts": section_diff("failed_attempts"),
            "pending": section_diff("pending"),
            "conflicts": section_diff("conflicts"),
            "sources": {"added": [item for item in lb_sources if item not in la_sources], "removed": [item for item in la_sources if item not in lb_sources]},
            "budget": {"a": left["content_json"].get("budget"), "b": right["content_json"].get("budget")},
            "input": {"a": left.get("input"), "b": right.get("input")},
            "v1_evidence_missing": not left["content_json"].get("claims") or not right["content_json"].get("claims"),
        }

    @app.get("/api/v1/handoffs/{handoff_id}", dependencies=[Depends(authenticate)])
    def get_handoff(handoff_id: str, format: str = "json") -> Response:
        handoff = store.get_handoff(handoff_id)
        if not handoff:
            raise HTTPException(status_code=404, detail="handoff not found")
        if format == "markdown":
            return PlainTextResponse(handoff["content_markdown"])
        if format != "json":
            raise HTTPException(status_code=422, detail="format must be json or markdown")
        return handoff

    @app.post("/api/v1/handoffs/{handoff_id}/export", dependencies=[Depends(authenticate)])
    def export_handoff(handoff_id: str) -> dict[str, str]:
        handoff = store.get_handoff(handoff_id)
        if not handoff:
            raise HTTPException(status_code=404, detail="handoff not found")
        return context.export_handoff(handoff)

    @app.get("/api/v1/handoffs/{handoff_id}/prompt", dependencies=[Depends(authenticate)], response_class=PlainTextResponse)
    def handoff_prompt(handoff_id: str) -> str:
        handoff = store.get_handoff(handoff_id)
        if not handoff:
            raise HTTPException(status_code=404, detail="handoff not found")
        return handoff["content_markdown"]

    @app.post("/api/v1/memory-runs", dependencies=[Depends(authenticate)], status_code=202)
    def create_memory_run(body: MemoryRunRequest) -> dict[str, Any]:
        is_canvas = bool(body.canvas_id or body.canvas_revision is not None or body.output_node_id)
        task: dict[str, Any] | None = None
        if not is_canvas:
            if not body.task_id:
                raise HTTPException(status_code=422, detail={"code": "INVALID_ARGUMENT", "message": "task_id or canvas output is required"})
            task = store.get_task(body.task_id)
            if not task:
                raise HTTPException(status_code=404, detail="task not found")
        input_hash = stable_hash(body.model_dump(mode="json"))
        claim_id: str | None = None
        claim_saved = False
        if body.request_id:
            try:
                state, row = store.claim_request_key("memory-run", body.request_id, input_hash)
            except ValueError as exc:
                raise error_response(exc) from exc
            if state == "existing":
                run = memories.get_run(str(row.get("result_id")))
                if run:
                    return run
            elif state == "in_flight":
                raise HTTPException(status_code=409, detail={"code": "REQUEST_IN_FLIGHT", "message": "request_id is already being processed"})
            else:
                claim_id = body.request_id

        def _check_remote() -> bool:
            if is_canvas:
                canvas = canvases.get_canvas(str(body.canvas_id), body.canvas_revision)
                if not canvas:
                    return False
                resolved = canvases.resolve_output_sources(
                    str(body.canvas_id), int(body.canvas_revision or 0), str(body.output_node_id)
                )
                return remote_denial_for_scope(
                    store,
                    resolved.get("project_id"),
                    source_project_ids=resolved.get("source_project_ids") or (),
                    require_attributed_sources=True,
                ) is None
            return remote_allowed(task or {})

        try:
            run = memories.start_run(body, remote_allowed=_check_remote)
            if claim_id and run.get("id"):
                store.save_request_key("memory-run", claim_id, input_hash, run["id"])
                claim_saved = True
            return run
        except (KeyError, PermissionError, ValueError, CanvasError) as exc:
            raise error_response(exc) from exc
        finally:
            if claim_id and not claim_saved:
                store.release_request_key("memory-run", claim_id)

    @app.post("/api/v1/memory-runs/estimate", dependencies=[Depends(authenticate)])
    def estimate_memory_run(body: MemoryRunRequest) -> dict[str, Any]:
        is_canvas = bool(body.canvas_id or body.canvas_revision is not None or body.output_node_id)
        task: dict[str, Any] | None = None
        if not is_canvas:
            if not body.task_id:
                raise HTTPException(status_code=422, detail={"code": "INVALID_ARGUMENT", "message": "task_id or canvas output is required"})
            task = store.get_task(body.task_id)
            if not task:
                raise HTTPException(status_code=404, detail="task not found")
        try:
            result = memories.estimate_run(body)
        except (KeyError, ValueError, CanvasError) as exc:
            raise error_response(exc) from exc
        if is_canvas:
            result["remote_allowed"] = remote_denial_for_scope(
                store,
                result.get("project_id"),
                source_project_ids=result.get("source_project_ids") or (),
                require_attributed_sources=True,
            ) is None
        else:
            result["remote_allowed"] = remote_allowed(task or {})
        return result

    @app.get("/api/v1/memory-runs/{run_id}", dependencies=[Depends(authenticate)])
    def get_memory_run(run_id: str) -> dict[str, Any]:
        run = memories.get_run(run_id)
        if not run:
            raise HTTPException(status_code=404, detail="memory run not found")
        return run

    @app.post("/api/v1/memory-runs/{run_id}/cancel", dependencies=[Depends(authenticate)])
    def cancel_memory_run(run_id: str) -> dict[str, Any]:
        try:
            return memories.cancel_run(run_id)
        except KeyError as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/memory-runs/{run_id}/retry", dependencies=[Depends(authenticate)])
    def retry_memory_run(run_id: str) -> dict[str, Any]:
        try:
            existing = memories.get_run(run_id)
            if not existing:
                raise KeyError("memory run not found")
            if existing.get("canvas_id"):
                def _check_retry_remote() -> bool:
                    try:
                        resolved = canvases.resolve_output_sources(
                            str(existing["canvas_id"]),
                            int(existing["canvas_revision"]),
                            str(existing["output_node_id"]),
                        )
                    except (KeyError, ValueError, CanvasError):
                        return False
                    return remote_denial_for_scope(
                        store,
                        resolved.get("project_id"),
                        source_project_ids=resolved.get("source_project_ids") or (),
                        require_attributed_sources=True,
                    ) is None

                return memories.retry_run(
                    run_id,
                    remote_allowed=_check_retry_remote,
                )
            task = store.get_task(existing["task_id"]) or {}
            return memories.retry_run(run_id, remote_allowed=lambda: remote_allowed(task))
        except (KeyError, ValueError, PermissionError) as exc:
            raise error_response(exc) from exc

    @app.get("/api/v1/memories", dependencies=[Depends(authenticate)])
    def list_memories(
        project_id: str | None = None,
        task_id: str | None = None,
        kind: str | None = None,
        state: str | None = None,
        query: str | None = None,
        limit: int = Query(50, ge=1, le=100),
        cursor: str | None = None,
    ) -> dict[str, Any]:
        try:
            return memories.list_memories(project_id=project_id, task_id=task_id, kind=kind, state=state, query=query, limit=limit, cursor=cursor)
        except ValueError as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/memories", dependencies=[Depends(authenticate)], status_code=201)
    def create_memory(body: MemoryCreateRequest) -> dict[str, Any]:
        claim_id: str | None = None
        claim_saved = False
        operation_input = ""
        try:
            if body.request_id:
                operation_input = stable_hash(body.model_dump(mode="json", exclude={"request_id"}))
                state, row = store.claim_request_key("memory-create", body.request_id, operation_input)
                if state == "existing":
                    memory = memories.get_memory(str(row.get("result_id")))
                    if memory:
                        return memory
                elif state == "in_flight":
                    raise HTTPException(status_code=409, detail={"code": "REQUEST_IN_FLIGHT", "message": "request_id is already being processed"})
                else:
                    claim_id = body.request_id
            memory = memories.create_memory(**body.model_dump(mode="json", exclude={"request_id"}))
            if claim_id:
                store.save_request_key("memory-create", claim_id, operation_input, memory["id"])
                claim_saved = True
            return memory
        except ValueError as exc:
            raise error_response(exc) from exc
        finally:
            if claim_id and not claim_saved:
                store.release_request_key("memory-create", claim_id)

    @app.get("/api/v1/memories/{memory_id}", dependencies=[Depends(authenticate)])
    def get_memory(memory_id: str, revision: int | None = None) -> dict[str, Any]:
        memory = memories.get_memory(memory_id, revision=revision)
        if not memory:
            raise HTTPException(status_code=404, detail="memory not found")
        return memory

    @app.patch("/api/v1/memories/{memory_id}", dependencies=[Depends(authenticate)])
    def patch_memory(memory_id: str, body: MemoryPatchRequest) -> dict[str, Any]:
        try:
            return memories.patch_memory(memory_id, body.model_dump(exclude_unset=True))
        except (KeyError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/memories/{memory_id}/review", dependencies=[Depends(authenticate)])
    def review_memory(memory_id: str, body: MemoryReviewRequest) -> dict[str, Any]:
        try:
            return memories.review_memory(
                memory_id,
                action=body.action,
                expected_revision=body.expected_revision,
                related_ids=body.related_ids,
                reason=body.reason,
            )
        except (KeyError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/canvases", dependencies=[Depends(authenticate)], status_code=201)
    def create_canvas(body: CanvasCreateRequest) -> dict[str, Any]:
        try:
            return canvases.create_canvas(body.task_id, body.title, body.graph, project_id=body.project_id)
        except (KeyError, CanvasError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.get("/api/v1/canvases", dependencies=[Depends(authenticate)])
    def list_canvases(
        task_id: str | None = None,
        project_id: str | None = None,
        unassociated: bool = False,
        q: str | None = None,
        limit: int = Query(20, ge=1, le=100),
    ) -> list[dict[str, Any]]:
        if task_id and not store.get_task(task_id):
            raise HTTPException(status_code=404, detail="task not found")
        return canvases.list_canvases(task_id=task_id, project_id=project_id, unassociated=unassociated, query=q, limit=limit)

    @app.get("/api/v1/canvases/page", dependencies=[Depends(authenticate)])
    def canvases_page(
        task_id: str | None = None,
        project_id: str | None = None,
        unassociated: bool = False,
        q: str | None = None,
        limit: int = Query(20, ge=1, le=100),
        cursor: str | None = None,
    ) -> dict[str, Any]:
        try:
            return canvases.canvas_page(
                task_id=task_id,
                project_id=project_id,
                unassociated=unassociated,
                query=q,
                limit=limit,
                cursor=cursor,
            )
        except (KeyError, CanvasError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.get("/api/v1/canvases/{canvas_id}", dependencies=[Depends(authenticate)])
    def get_canvas(canvas_id: str, revision: int | None = None) -> dict[str, Any]:
        canvas = canvases.get_canvas(canvas_id, revision=revision)
        if not canvas:
            raise HTTPException(status_code=404, detail="canvas or revision not found")
        return canvas

    @app.put("/api/v1/canvases/{canvas_id}", dependencies=[Depends(authenticate)])
    def save_canvas(canvas_id: str, body: CanvasSaveRequest) -> dict[str, Any]:
        try:
            return canvases.save_canvas(canvas_id, body)
        except (KeyError, CanvasError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.patch("/api/v1/canvases/{canvas_id}/association", dependencies=[Depends(authenticate)])
    def associate_canvas(canvas_id: str, body: CanvasAssociationRequest) -> dict[str, Any]:
        try:
            return canvases.associate_canvas(canvas_id, body)
        except (KeyError, CanvasError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/canvases/{canvas_id}/preview", dependencies=[Depends(authenticate)])
    def preview_canvas(canvas_id: str, body: CanvasPreviewRequest) -> dict[str, Any]:
        try:
            return canvases.preview(canvas_id, body.revision, body.output_node_id)
        except (KeyError, CanvasError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/contexts/preview", dependencies=[Depends(authenticate)])
    def preview_context(body: ContextPreviewRequest) -> dict[str, Any]:
        try:
            return previews.preview(body)
        except (KeyError, PermissionError, ValueError, CanvasError, ContextError) as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/contexts/commit", dependencies=[Depends(authenticate)], status_code=201)
    def commit_context(body: ContextCommitRequest) -> dict[str, Any]:
        try:
            return previews.commit(body.preview_id, body.input_hash, body.content_hash, request_id=body.request_id)
        except (KeyError, ValueError, ContextError) as exc:
            raise error_response(exc) from exc

    @app.get("/api/v1/tags", dependencies=[Depends(authenticate)])
    def list_tags(
        project_id: str | None = None,
        dimension: str | None = None,
        include_global: bool = True,
        include_pending: bool = True,
    ) -> list[dict[str, Any]]:
        return tags.list_tags(
            project_id=project_id,
            dimension=dimension,
            include_global=include_global,
            include_pending=include_pending,
        )

    @app.post("/api/v1/tags", dependencies=[Depends(authenticate)], status_code=201)
    def create_tag(body: TagCreateRequest) -> dict[str, Any]:
        try:
            return tags.create_tag(
                scope=body.scope,
                scope_id=body.scope_id,
                dimension=body.dimension,
                display_name=body.display_name,
                status="active",
                created_by="manual",
                aliases=body.aliases,
            )
        except (KeyError, TagError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.get("/api/v1/tags/bindings", dependencies=[Depends(authenticate)])
    def list_object_tags(
        object_type: str = Query(...),
        object_id: str = Query(...),
        include_rejected: bool = False,
    ) -> list[dict[str, Any]]:
        return tags.list_object_tags(object_type, object_id, include_rejected=include_rejected)

    @app.post("/api/v1/tags/suggest", dependencies=[Depends(authenticate)])
    def suggest_tags(body: TagSuggestRequest) -> dict[str, Any]:
        try:
            return tags.suggest_tags(body)
        except (KeyError, PermissionError, TagError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.post("/api/v1/tags/review", dependencies=[Depends(authenticate)])
    def review_tags(body: TagReviewRequest) -> dict[str, Any]:
        try:
            return tags.review_tag(body)
        except (KeyError, TagError, ValueError) as exc:
            raise error_response(exc) from exc

    @app.get("/api/v1/search/objects", dependencies=[Depends(authenticate)])
    def search_objects(
        q: str | None = None,
        project_id: str | None = None,
        object_types: list[str] | None = Query(None),
        purpose: list[str] | None = Query(None),
        topic: list[str] | None = Query(None),
        tool: list[str] | None = Query(None),
        limit: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        return tags.search_objects(
            query=q,
            project_id=project_id,
            object_types=object_types,
            purpose_tags=purpose,
            topic_tags=topic,
            tool_tags=tool,
            limit=limit,
        )

    @app.get("/api/v1/settings/policies", dependencies=[Depends(authenticate)])
    def get_policies() -> dict[str, Any]:
        return {
            "mcp_policy": store.get_setting("mcp_policy", {}) or {},
            "project_policies": store.get_setting("project_policies", {}) or {},
        }

    @app.put("/api/v1/settings/policies", dependencies=[Depends(authenticate)])
    def put_policies(body: dict[str, Any]) -> dict[str, Any]:
        allowed_keys = {"mcp_policy", "project_policies"}
        unknown = set(body) - allowed_keys
        if unknown:
            raise HTTPException(status_code=422, detail=f"unknown policy keys: {sorted(unknown)}")
        if "mcp_policy" in body:
            store.set_setting("mcp_policy", body["mcp_policy"] or {})
        if "project_policies" in body:
            store.set_setting("project_policies", body["project_policies"] or {})
        previews.invalidate_cache()
        return get_policies()

    @app.get("/api/v1/reports/daily", dependencies=[Depends(authenticate)])
    def daily_report(day: str | None = None) -> dict[str, Any]:
        return reports.daily_report(day)

    @app.get("/api/v1/reports/weekly", dependencies=[Depends(authenticate)])
    def weekly_report(end_day: str | None = None) -> dict[str, Any]:
        return reports.weekly_report(end_day)

    @app.get("/api/v1/reports/usage", dependencies=[Depends(authenticate)])
    def usage_report(day: str | None = None) -> dict[str, Any]:
        return store.usage_summary(day)

    return app


def run() -> None:
    configure_logging(os.environ.get("AMH_LOG_LEVEL", "INFO"))
    uvicorn.run(
        create_app(),
        host=os.environ.get("AMH_HOST", "127.0.0.1"),
        port=int(os.environ.get("AMH_PORT", "8765")),
        reload=False,
    )


if __name__ == "__main__":
    run()
