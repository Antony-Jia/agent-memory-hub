"""v0.5.3 quality evaluation: fixed fixtures under tests/fixtures/quality/.

Each fixture describes sanitized source events plus expectations about what the
pipeline must preserve, exclude or reject. Model responses are replayed from the
fixture itself so the suite is deterministic and safe for CI.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from packages.contracts.canvases import CanvasEdge, CanvasGraph, CanvasNode
from packages.contracts.contexts import ContextPreviewRequest
from packages.contracts.events import AgentEvent
from packages.contracts.memories import MemoryRunRequest, MemorySelection
from packages.contracts.sessions import AgentSource, SessionInfo
from packages.contracts.tasks import Task
from services.core.api.main import create_app
from services.core.canvas_engine.engine import CanvasEngine
from services.core.context_engine.engine import ContextEngine
from services.core.context_engine.preview import ContextError, ContextPreviewService, estimate_tokens
from services.core.database.schema import SCHEMA_VERSION
from services.core.database.store import SQLiteStore
from services.core.memory_engine.engine import MemoryEngine

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "quality"
BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)


def load_fixtures() -> list[dict]:
    fixtures = []
    for path in sorted(FIXTURE_DIR.glob("*.json")):
        fixtures.append({**json.loads(path.read_text()), "_path": path.name})
    return fixtures


class FixtureLLM:
    """Replayable model double: returns the fixture's scripted candidates."""

    config = type("Config", (), {"model": "fixture-replay"})()

    def __init__(self, candidates: list[dict]):
        self.candidates = candidates
        self.calls = 0

    def complete_json(self, **kwargs):
        self.calls += 1
        return {"candidates": self.candidates}


def seed_fixture(tmp_path: Path, fixture: dict):
    store = SQLiteStore(tmp_path / f"{fixture['id']}.db")
    project_id = store.upsert_project("/tmp/quality-project", "quality-project")
    providers = {session.get("provider", "pi") for session in fixture.get("sessions", [])}
    source_ids = {}
    for provider in providers:
        source_ids[provider] = store.upsert_source(
            AgentSource(provider=provider, display_name=provider, root_path=f"/tmp/{provider}-quality")
        )
    session_ids: dict[str, str] = {}
    for session in fixture.get("sessions", [{"key": "s1", "provider": "pi", "title": "session"}]):
        session_ids[session["key"]] = store.upsert_session(
            SessionInfo(
                source_id=source_ids[session.get("provider", "pi")],
                source_session_id=f"fixture-{session['key']}",
                project_id=project_id,
                title=session.get("title") or session["key"],
            )
        )
    sequence_by_session: dict[str, int] = {}
    for event in fixture.get("events", []):
        key = event["session"]
        sequence = sequence_by_session.get(key, 0)
        sequence_by_session[key] = sequence + 1
        content = str(event.get("content") or "")
        if event.get("repeat"):
            content = content * int(event["repeat"])
        agent_event = AgentEvent(
            source=event.get("provider") or next(iter(providers), "pi"),
            source_session_id=f"fixture-{key}",
            sequence_no=sequence,
            timestamp=BASE_TIME + timedelta(minutes=int(event.get("minute", sequence))),
            type=event.get("type", "user.message"),
            actor=event.get("actor", "user"),
            payload={"content": content},
        )
        store.insert_events(session_ids[key], [agent_event])
    # Resolve real event ids per session, in insertion order.
    event_ids_by_session: dict[str, list[str]] = {}
    for key, session_id in session_ids.items():
        events, _coverage = store.materialize_session_events(session_id)
        event_ids_by_session[key] = [str(event["id"]) for event in events]
    task_spec = fixture.get("task") or {}
    task_id = store.create_task(
        Task(
            title=task_spec.get("title", fixture["id"]),
            objective=task_spec.get("objective", "quality eval"),
            project_id=project_id,
        )
    )
    for key in task_spec.get("link_sessions", list(session_ids)):
        store.link_task_session(task_id, session_ids[key])
    return store, {
        "task_id": task_id,
        "project_id": project_id,
        "session_ids": session_ids,
        "event_ids_by_session": event_ids_by_session,
    }


def resolve_event_refs(value, ctx):
    """Replace '$event:N' placeholders with real event ids (flattened fixture order)."""
    if isinstance(value, str) and value.startswith("$event:"):
        index = int(value.split(":", 1)[1])
        ordered = [eid for key in sorted(ctx["event_ids_by_session"]) for eid in ctx["event_ids_by_session"][key]]
        return ordered[index]
    if isinstance(value, list):
        return [resolve_event_refs(item, ctx) for item in value]
    if isinstance(value, dict):
        return {key: resolve_event_refs(item, ctx) for key, item in value.items()}
    return value


def memory_items(engine: MemoryEngine, ctx: dict) -> list[dict]:
    return engine.list_memories(task_id=ctx["task_id"], project_id=ctx["project_id"], limit=500)["items"]


def assert_memory_expectations(engine: MemoryEngine, ctx: dict, expect: dict):
    items = memory_items(engine, ctx)
    contents = [str(item.get("content") or "") for item in items]
    for needle in expect.get("memories_include", []):
        assert any(needle in content for content in contents), f"missing memory containing {needle!r}: {contents}"
    for needle in expect.get("memories_exclude", []):
        assert not any(needle in content for content in contents), f"forbidden memory containing {needle!r}: {contents}"
    for kind, needles in (expect.get("memories_exclude_by_kind") or {}).items():
        kind_contents = [str(item.get("content") or "") for item in items if item.get("kind") == kind]
        for needle in needles:
            assert not any(needle in content for content in kind_contents), f"forbidden {kind} memory containing {needle!r}: {kind_contents}"
    if "max_memories" in expect:
        assert len(items) <= expect["max_memories"], f"too many memories: {len(items)}"
    if "min_memories" in expect:
        assert len(items) >= expect["min_memories"], f"too few memories: {len(items)}"
    for needle, count in (expect.get("memories_count_contains") or {}).items():
        matched = sum(1 for content in contents if needle in content)
        assert matched == count, f"expected {count} memories containing {needle!r}, got {matched}: {contents}"
    if expect.get("confirm_all"):
        for item in items:
            if item.get("state") == "candidate":
                engine.review_memory(item["id"], action="confirm", expected_revision=item["current_revision"])
    effective = engine.effective_memories(task_id=ctx["task_id"], project_id=ctx["project_id"])
    effective_text = "\n".join(str(item.get("content") or "") for item in effective)
    for needle in expect.get("effective_include", []):
        assert needle in effective_text, f"effective memories missing {needle!r}: {effective_text}"
    for needle in expect.get("effective_exclude", []):
        assert needle not in effective_text, f"effective memories contain forbidden {needle!r}: {effective_text}"
    for item in items:
        for evidence in item.get("evidence") or []:
            assert evidence.get("event_id"), f"memory {item['id']} has evidence without event_id"


def run_memory_suite(tmp_path: Path, fixture: dict):
    store, ctx = seed_fixture(tmp_path, fixture)
    engine = MemoryEngine(store)
    selections = [
        MemorySelection(session_id=ctx["session_ids"][selection["session"]])
        for selection in fixture.get("selections") or [{"session": key} for key in ctx["session_ids"]]
    ]
    request = MemoryRunRequest(task_id=ctx["task_id"], selections=selections, mode="local")
    run = engine.create_run(request)
    assert run["status"] in {"succeeded", "partial"}, run
    assert_memory_expectations(engine, ctx, fixture.get("expect") or {})
    store.close()


def run_remote_suite(tmp_path: Path, fixture: dict):
    store, ctx = seed_fixture(tmp_path, fixture)
    candidates = resolve_event_refs(fixture.get("llm_candidates") or [], ctx)
    llm = FixtureLLM(candidates)
    engine = MemoryEngine(store, llm=llm)
    selections = [
        MemorySelection(session_id=ctx["session_ids"][selection["session"]])
        for selection in fixture.get("selections") or [{"session": key} for key in ctx["session_ids"]]
    ]
    request = MemoryRunRequest(task_id=ctx["task_id"], selections=selections, mode="remote")
    run = engine.create_run(request, remote_allowed=True)
    assert run["status"] in {"succeeded", "partial"}, run
    assert llm.calls >= 1
    assert_memory_expectations(engine, ctx, fixture.get("expect") or {})
    store.close()


def run_context_package_suite(tmp_path: Path, fixture: dict):
    store, ctx = seed_fixture(tmp_path, fixture)
    engine = ContextEngine(store)
    package = engine.build_package(ctx["task_id"], use_llm=False)
    expect = fixture.get("expect") or {}

    def section_text(names: list[str]) -> str:
        parts = []
        for name in names:
            value = getattr(package, name, None)
            if isinstance(value, list):
                parts.extend(str(item.get("text") if isinstance(item, dict) else item) for item in value)
            elif value:
                parts.append(str(value))
        return "\n".join(parts)

    decisions_text = section_text(["decisions"])
    for needle in expect.get("decisions_include", []):
        assert needle in decisions_text, f"decisions missing {needle!r}: {decisions_text}"
    for needle in expect.get("decisions_exclude", []):
        assert needle not in decisions_text, f"decisions contain forbidden {needle!r}: {decisions_text}"
    constraints_text = section_text(["constraints"])
    for needle in expect.get("constraints_include", []):
        assert needle in constraints_text, f"constraints missing {needle!r}: {constraints_text}"
    for needle in expect.get("constraints_exclude", []):
        assert needle not in constraints_text, f"constraints contain forbidden {needle!r}: {constraints_text}"
    if "conflicts_min" in expect:
        assert len(package.conflicts or []) >= expect["conflicts_min"]
    handoff = engine.create_handoff(ctx["task_id"], use_llm=False)
    markdown = handoff.content_markdown
    for needle in expect.get("handoff_include", []):
        assert needle in markdown, f"handoff markdown missing {needle!r}"
    for needle in expect.get("handoff_exclude", []):
        assert needle not in markdown, f"handoff markdown contains forbidden {needle!r}"
    store.close()


def build_fixture_canvas(store: SQLiteStore, ctx: dict, fixture: dict) -> tuple[CanvasEngine, str]:
    spec = fixture.get("canvas") or {}
    node_ids: dict[str, str] = {}
    nodes: list[CanvasNode] = []
    for output in spec.get("outputs", [{"key": "out", "label": "输出"}]):
        node_ids[output["key"]] = f"node-{output['key']}"
        nodes.append(CanvasNode(id=node_ids[output["key"]], type="context", label=output.get("label"), data={}, position={"x": 500, "y": 100}))
    for index, node in enumerate(spec.get("nodes", [])):
        node_id = f"node-{node['key']}"
        node_ids[node["key"]] = node_id
        data: dict = {}
        if node["type"] == "session":
            data["session_id"] = ctx["session_ids"][node["session"]]
        elif node["type"] == "excerpt":
            event_ids = []
            for needle in node.get("events_contains", []):
                for session_key, ids in ctx["event_ids_by_session"].items():
                    events, _ = store.materialize_session_events(ctx["session_ids"][session_key])
                    for event in events:
                        if needle in str(event.get("content_text") or ""):
                            event_ids.append(str(event["id"]))
            data["event_ids"] = event_ids
        elif node["type"] == "memory":
            data["memory_id"] = node["memory_id"]
        nodes.append(
            CanvasNode(
                id=node_id,
                type=node["type"],
                label=node.get("label"),
                data=data,
                position={"x": 80 + (index % 3) * 240, "y": 200 + (index // 3) * 140},
            )
        )
    edges = [
        CanvasEdge(
            id=f"edge-{index}",
            source=node_ids[edge["source"]],
            target=node_ids[edge["target"]],
            type=edge.get("type", "include"),
            pinned=bool(edge.get("pinned")),
        )
        for index, edge in enumerate(spec.get("edges", []))
    ]
    engine = CanvasEngine(store)
    canvas = engine.create_canvas(ctx["task_id"], fixture["id"], CanvasGraph(nodes=nodes, edges=edges))
    return engine, canvas["id"]


def run_preview_budget_suite(tmp_path: Path, fixture: dict):
    store, ctx = seed_fixture(tmp_path, fixture)
    canvas_engine, canvas_id = build_fixture_canvas(store, ctx, fixture)
    service = ContextPreviewService(store)
    canvas = canvas_engine.get_canvas(canvas_id) or {}
    budget = int(fixture.get("budget_tokens") or 8000)
    expect = fixture.get("expect") or {}
    for output_key, output_expect in (expect.get("outputs") or {"out": expect}).items():
        output_node_id = f"node-{output_key}"
        result = service.preview(
            ContextPreviewRequest(
                task_id=ctx["task_id"],
                canvas_id=canvas_id,
                canvas_revision=int(canvas.get("current_revision") or 1),
                output_node_id=output_node_id,
                budget_tokens=budget,
                strict=False,
                use_llm=False,
            )
        )
        text = result["text"]
        for needle in output_expect.get("preview_include", []):
            assert needle in text, f"{fixture['id']}/{output_key} preview missing {needle!r}"
        for needle in output_expect.get("preview_exclude", []):
            assert needle not in text, f"{fixture['id']}/{output_key} preview contains forbidden {needle!r}"
        counter = estimate_tokens
        assert counter(text) <= int(result["budget"]["effective_tokens"]), "preview exceeds effective budget"
    if fixture.get("budget_edge"):
        # Iteratively discover the true floor: the first BUDGET_TOO_SMALL only
        # reports the fixed header; pinned items raise it on the next pass.
        output_node_id = "node-out"
        floor = None
        budget_probe = 1
        for _ in range(4):
            try:
                service.preview(
                    ContextPreviewRequest(
                        task_id=ctx["task_id"], canvas_id=canvas_id, canvas_revision=1,
                        output_node_id=output_node_id, budget_tokens=budget_probe, strict=False, use_llm=False,
                    )
                )
                floor = budget_probe
                break
            except ContextError as exc:
                assert exc.code == "BUDGET_TOO_SMALL", exc
                minimum = int(exc.details.get("minimum_required_tokens") or 0)
                assert minimum > budget_probe, f"budget floor did not advance: {budget_probe} -> {minimum}"
                budget_probe = minimum
        assert floor is not None and floor > 1, "could not find a feasible budget"
        ok = service.preview(
            ContextPreviewRequest(
                task_id=ctx["task_id"], canvas_id=canvas_id, canvas_revision=1,
                output_node_id=output_node_id, budget_tokens=floor, strict=False, use_llm=False,
            )
        )
        assert estimate_tokens(ok["text"]) <= floor
        with pytest.raises(ContextError) as exc_info:
            service.preview(
                ContextPreviewRequest(
                    task_id=ctx["task_id"], canvas_id=canvas_id, canvas_revision=1,
                    output_node_id=output_node_id, budget_tokens=floor - 1, strict=False, use_llm=False,
                )
            )
        assert exc_info.value.code == "BUDGET_TOO_SMALL"
    store.close()


def run_lifecycle_suite(tmp_path: Path, fixture: dict):
    store, ctx = seed_fixture(tmp_path, fixture)
    engine = ContextEngine(store)
    memory_engine = MemoryEngine(store)
    spec = fixture.get("memory") or {}
    event = store.materialize_session_events(ctx["session_ids"]["s1"])[0][0]
    memory = memory_engine.create_memory(
        scope=spec.get("scope", "task"),
        scope_id=ctx["task_id"] if spec.get("scope", "task") == "task" else ctx["project_id"],
        kind=spec.get("kind", "decision"),
        subject=spec.get("subject", "fixture"),
        content=spec["content"],
        evidence=[{"session_id": ctx["session_ids"]["s1"], "event_id": event["id"], "role": "user", "quote": spec["evidence_contains"]}],
    )
    memory_engine.review_memory(memory["id"], action="confirm", expected_revision=memory["current_revision"])
    handoff = engine.create_handoff(ctx["task_id"], use_llm=False)
    markdown_before = handoff.content_markdown
    patched = memory_engine.patch_memory(memory["id"], {"content": fixture["expect"]["memory_patch_content"]})
    stored = store.get_handoff(handoff.id)
    assert stored["content_markdown"] == markdown_before, "stored handoff was rewritten after memory patch"
    # Edited memories return to candidate and must be re-confirmed before they
    # influence new previews; the stale snapshot must remain untouched either way.
    memory_engine.review_memory(patched["id"], action="confirm", expected_revision=patched["current_revision"])
    package = engine.build_package(ctx["task_id"], use_llm=False)
    package_text = "\n".join([*(package.decisions or []), *(package.constraints or []), *(package.completed or [])])
    for needle in fixture["expect"].get("handoff_exclude_after_patch", []):
        assert needle not in stored["content_markdown"]
    for needle in fixture["expect"].get("new_package_include", []):
        assert needle in package_text, f"new package missing {needle!r}: {package_text}"
    store.close()


RUNNERS = {
    "memory-local": run_memory_suite,
    "memory-remote": run_remote_suite,
    "context-package": run_context_package_suite,
    "context-preview-budget": run_preview_budget_suite,
    "lifecycle": run_lifecycle_suite,
}


def test_quality_fixtures_all_suites(tmp_path):
    fixtures = load_fixtures()
    assert fixtures, "no quality fixtures found"
    for fixture in fixtures:
        suite = fixture.get("suite")
        assert suite in RUNNERS, f"{fixture['id']}: unknown suite {suite!r}"
        RUNNERS[suite](tmp_path / fixture["id"], fixture)


MIGRATION_FIXTURE = FIXTURE_DIR / "migration" / "v1_seed.sql"
MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "services" / "core" / "database" / "migrations"


def _content_hashes(path: Path) -> dict[str, str]:
    import hashlib

    conn = sqlite3.connect(path)
    events = {row[0]: row[1] for row in conn.execute("SELECT id, content_text FROM events")}
    handoffs = {row[0]: row[1] for row in conn.execute("SELECT id, content_markdown FROM handoffs")}
    conn.close()
    return {
        "events": {key: hashlib.sha256((value or "").encode()).hexdigest() for key, value in events.items()},
        "handoffs": {key: hashlib.sha256((value or "").encode()).hexdigest() for key, value in handoffs.items()},
    }


def _seed_v1_db(path: Path) -> dict[str, str]:
    conn = sqlite3.connect(path)
    conn.executescript(MIGRATION_FIXTURE.read_text())
    conn.commit()
    conn.close()
    return _content_hashes(path)


def test_v1_fixture_upgrades_with_backup_and_preserves_content(tmp_path):
    db = tmp_path / "v1-upgrade.db"
    before = _seed_v1_db(db)
    store = SQLiteStore(db)
    assert store.schema_version() == SCHEMA_VERSION
    assert store.get_event("evt-1")["content_text"] == "决定采用本地缓存，必须保留离线能力"
    assert store.get_handoff("hof-1")["content_markdown"] == "# fixture handoff markdown"
    assert store.get_handoff("hof-1")["kind"] == "legacy"
    after = _content_hashes(db)
    assert after == before, "migration changed pre-existing event or handoff content"
    backups = list(tmp_path.glob("v1-upgrade.db.backup-v1-*"))
    assert backups, "pre-migration backup was not created"
    backup_conn = sqlite3.connect(backups[0])
    assert backup_conn.execute("SELECT COUNT(*) FROM handoffs").fetchone()[0] == 1
    backup_conn.close()
    store.close()


def test_interrupted_migration_resumes_and_preserves_content(tmp_path):
    db = tmp_path / "v1-interrupted.db"
    before = _seed_v1_db(db)
    # Simulate a crash after v2 was applied but before v3-v5 ran.
    conn = sqlite3.connect(db)
    conn.executescript((MIGRATIONS_DIR / "002_v02.sql").read_text())
    conn.execute("INSERT INTO schema_migrations(version) VALUES (2)")
    conn.commit()
    conn.close()
    store = SQLiteStore(db)
    assert store.schema_version() == SCHEMA_VERSION
    assert _content_hashes(db) == before
    store.close()


def test_api_and_mcp_serve_upgraded_database_simultaneously(tmp_path):
    db = tmp_path / "v1-concurrent.db"
    _seed_v1_db(db)
    store = SQLiteStore(db)
    store.close()
    client = TestClient(create_app(SQLiteStore(db), auth_enabled=False))

    async def run_mcp_client():
        env = {**os.environ, "AMH_DB": str(db), "AMH_OPENCODE_ENABLED": "0"}
        params = StdioServerParameters(command=sys.executable, args=["-m", "services.core.mcp.server"], env=env)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                # API reads while the MCP server process holds the same database.
                listing = client.get("/api/v1/handoffs", params={"task_id": "task-1"})
                assert listing.status_code == 200, listing.text
                markdown = client.get("/api/v1/handoffs/hof-1", params={"format": "markdown"})
                assert markdown.status_code == 200
                assert "fixture handoff" in markdown.text
                handoff = await session.call_tool("get_handoff", {"task_id": "task-1", "format": "markdown"})
                assert not handoff.isError
                events = await session.call_tool("get_session_events", {"session_id": "sess-1", "limit": 10})
                assert not events.isError

    asyncio.run(run_mcp_client())
