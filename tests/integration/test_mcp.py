from services.core.database.store import SQLiteStore
from services.core.mcp.server import MCPReadOnlyServer, create_mcp_server


def test_mcp_server_factory_and_readonly_call(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    server = create_mcp_server(store)
    assert server.name == "agent-memory-hub"
    service = MCPReadOnlyServer(store)
    assert service.call("list_tasks") == []
    try:
        service.call("thread/delete", {})
    except ValueError as exc:
        assert "forbidden" in str(exc)
    else:
        raise AssertionError("mutation-like unknown method must not be exposed")
    store.close()


def test_mcp_session_events_response_budget_sets_explicit_continuation(tmp_path):
    from datetime import datetime, timezone
    from packages.contracts.events import AgentEvent
    from packages.contracts.sessions import AgentSource, SessionInfo

    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="large-events"))
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="large-events",
                sequence_no=index,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="assistant.message",
                actor="assistant",
                payload={"content": f"{index:02d}-" + "x" * 7900},
            )
            for index in range(40)
        ],
    )
    service = MCPReadOnlyServer(store)
    first = service.call("get_session_events", {"session_id": session_id, "limit": 50})
    assert first["response_limited"] is True
    assert len(first["items"]) < 40
    assert first["next_cursor"]
    assert any("256 KiB" in item for item in first["warnings"])
    seen = set()
    cursor = first["next_cursor"]
    current = first
    for _ in range(5):
        ids = {item["id"] for item in current["items"]}
        assert not seen & ids
        seen |= ids
        if not current.get("next_cursor"):
            break
        current = service.call("get_session_events", {"session_id": session_id, "limit": 50, "cursor": current["next_cursor"]})
    assert len(seen) == 40
    store.close()


def _seed_projects(store, counts: dict[str, int]):
    from packages.contracts.sessions import AgentSource, SessionInfo

    source_id = store.list_sources()[0]["id"] if store.list_sources() else store.upsert_source(
        AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi")
    )
    project_ids = {}
    for name, count in counts.items():
        project_id = store.upsert_project(f"/tmp/{name}", name)
        project_ids[name] = project_id
        for index in range(count):
            store.upsert_session(
                SessionInfo(source_id=source_id, source_session_id=f"{name}-{index}", project_id=project_id, title=f"{name} {index}")
            )
    return project_ids


def test_mcp_list_sessions_paginates_all_and_binds_scope(tmp_path):
    import pytest

    from packages.contracts.sessions import AgentSource
    from services.core.mcp.server import MCPReadOnlyServer

    store = SQLiteStore(tmp_path / "amh.db")
    store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    projects = _seed_projects(store, {"allowed": 25, "denied": 30})
    allowed, denied = projects["allowed"], projects["denied"]
    store.set_setting("mcp_policy", {"project_ids": [allowed]})
    service = MCPReadOnlyServer(store)

    seen: list[str] = []
    cursor = None
    for _ in range(10):
        page = service.call("list_sessions", {"limit": 10, "cursor": cursor})
        seen.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 25
    assert all(item["project_id"] == allowed for item in service.call("list_sessions", {"limit": 100})["items"])

    first = service.call("list_sessions", {"project_id": allowed, "limit": 10})
    assert first["has_more"] is True and first["next_cursor"]
    store.set_setting("mcp_policy", {"project_ids": [allowed, denied]})
    with pytest.raises(ValueError, match="STALE_CURSOR"):
        service.call("list_sessions", {"project_id": allowed, "limit": 10, "cursor": first["next_cursor"]})
    store.close()


def test_mcp_list_projects_and_canvases_paginate(tmp_path):
    from packages.contracts.canvases import CanvasEdge, CanvasGraph, CanvasNode
    from packages.contracts.sessions import AgentSource
    from packages.contracts.tasks import Task
    from services.core.canvas_engine.engine import CanvasEngine
    from services.core.mcp.server import MCPReadOnlyServer

    store = SQLiteStore(tmp_path / "amh.db")
    store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    _seed_projects(store, {"p1": 0, "p2": 0, "p3": 0})
    service = MCPReadOnlyServer(store)
    seen_projects: list[str] = []
    cursor = None
    for _ in range(5):
        page = service.call("list_projects", {"limit": 2, "cursor": cursor})
        seen_projects.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen_projects) == 3

    task_id = store.create_task(Task(title="画布分页", objective="验证"))
    engine = CanvasEngine(store)
    for index in range(101):
        engine.create_canvas(
            task_id,
            f"画布{index}",
            CanvasGraph(nodes=[CanvasNode(id="out", type="context")]),
        )
    seen_canvases: list[str] = []
    cursor = None
    for _ in range(5):
        page = service.call("list_canvases", {"task_id": task_id, "limit": 30, "cursor": cursor})
        seen_canvases.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen_canvases) == len(set(seen_canvases)) == 101
    store.close()


def test_mcp_search_memories_page_filters_invalid_before_pagination(tmp_path):
    import pytest

    from packages.contracts.sessions import AgentSource
    from services.core.memory_engine.engine import MemoryEngine
    from services.core.mcp.server import MCPReadOnlyServer

    store = SQLiteStore(tmp_path / "amh.db")
    store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/mem-project", "mem-project")
    engine = MemoryEngine(store)
    valid_ids = []
    for index in range(25):
        memory = engine.create_memory(
            scope="project", scope_id=project_id, kind="fact", subject=f"有效主题{index}", content=f"有效记忆{index}", state="confirmed"
        )
        valid_ids.append(memory["id"])
    conflicted_a = engine.create_memory(scope="project", scope_id=project_id, kind="decision", subject="同一主题", content="版本一", state="confirmed")
    conflicted_b = engine.create_memory(scope="project", scope_id=project_id, kind="decision", subject="同一主题", content="版本二", state="confirmed")

    service = MCPReadOnlyServer(store)
    legacy = service.call("search_memories", {"project_id": project_id, "limit": 20})
    assert len(legacy) == 20
    legacy_ids = {item["id"] for item in legacy}
    assert conflicted_a["id"] not in legacy_ids and conflicted_b["id"] not in legacy_ids

    seen: set[str] = set()
    first_cursor = None
    cursor = None
    for _ in range(10):
        page = service.call("search_memories_page", {"project_id": project_id, "limit": 10, "cursor": cursor})
        if first_cursor is None:
            first_cursor = page["next_cursor"]
        seen.update(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 25
    assert conflicted_a["id"] not in seen and conflicted_b["id"] not in seen
    with pytest.raises(ValueError, match="STALE_CURSOR"):
        service.call("search_memories_page", {"project_id": project_id, "query": "不存在的查询", "cursor": first_cursor})
    store.close()


def test_mcp_get_handoff_cursor_binds_content_and_scope(tmp_path):
    import pytest

    from packages.contracts.handoffs import HandoffRecord
    from packages.contracts.sessions import AgentSource
    from packages.contracts.tasks import Task
    from services.core.mcp.server import MCPReadOnlyServer

    store = SQLiteStore(tmp_path / "amh.db")
    store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/ho-project", "ho-project")
    task_id = store.create_task(Task(title="交接", objective="验证游标", project_id=project_id))
    content = "交接正文段落。" * 5000
    handoff_id = store.create_handoff(
        HandoffRecord(task_id=task_id, target_agent="codex", content_json={"version": 2}, content_markdown=content),
        kind="manual",
    )
    service = MCPReadOnlyServer(store)
    first = service.call("get_handoff", {"handoff_id": handoff_id, "format": "markdown"})
    assert first["next_cursor"] and first["next_text_offset"] is not None
    second = service.call("get_handoff", {"handoff_id": handoff_id, "format": "markdown", "cursor": first["next_cursor"]})
    assert first["content"] + second["content"] == content
    with pytest.raises(ValueError, match="STALE_CURSOR"):
        service.call("get_handoff", {"handoff_id": handoff_id, "format": "json", "cursor": first["next_cursor"]})
    store.set_setting("mcp_policy", {"project_ids": ["some-other-project"]})
    with pytest.raises(ValueError):
        service.call("get_handoff", {"handoff_id": handoff_id, "format": "markdown", "cursor": first["next_cursor"]})
    store.close()


def test_mcp_preview_context_strict_budget_and_model(tmp_path):
    import pytest

    from packages.contracts.sessions import AgentSource, SessionInfo
    from packages.contracts.tasks import Task
    from services.core.context_engine.preview import ContextError
    from services.core.mcp.server import MCPReadOnlyServer

    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s1"))
    task_id = store.create_task(Task(title="预览", objective="严格预算"))
    store.link_task_session(task_id, session_id)
    service = MCPReadOnlyServer(store)
    with pytest.raises(ContextError) as exc:
        service.call("preview_context", {"task_id": task_id, "model": "unknown-model", "strict": True, "budget_tokens": 8000})
    assert exc.value.code == "TOKENIZER_UNAVAILABLE"
    ok = service.call("preview_context", {"task_id": task_id, "model": "gpt-4o", "strict": True, "budget_tokens": 8000})
    assert ok["budget"]["counter"].startswith("tiktoken")
    store.close()


def test_mcp_create_handoff_preview_idempotent_after_cache_expiry(tmp_path):
    import pytest

    from datetime import datetime, timezone

    from packages.contracts.contexts import ContextPreviewRequest
    from packages.contracts.events import AgentEvent
    from packages.contracts.sessions import AgentSource, SessionInfo
    from packages.contracts.tasks import Task
    from services.core.canvas_engine.engine import stable_hash
    from services.core.mcp.server import MCPReadOnlyServer

    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s1"))
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s1",
                sequence_no=0,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="assistant.message",
                actor="assistant",
                payload={"content": "已完成索引写入"},
            )
        ],
    )
    task_id = store.create_task(Task(title="交接", objective="验证幂等"))
    store.link_task_session(task_id, session_id)
    service = MCPReadOnlyServer(store)
    preview = service.previews.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=8000))
    params = {
        "task_id": task_id,
        "preview_id": preview["preview_id"],
        "input_hash": preview["input_hash"],
        "content_hash": preview["content_hash"],
        "request_id": "mcp-req-1",
    }
    first = service.call("create_handoff", params)
    assert first["id"]
    service.previews.cache.clear()
    second = service.call("create_handoff", params)
    assert second["id"] == first["id"]

    op_input = stable_hash(
        {
            "preview_id": str(preview["preview_id"]),
            "input_hash": str(preview["input_hash"]),
            "content_hash": str(preview["content_hash"]),
        }
    )
    state, _row = store.claim_request_key("context-commit", "mcp-req-2", op_input)
    assert state == "reserved"
    with pytest.raises(ValueError, match="REQUEST_IN_FLIGHT"):
        service.call("create_handoff", {**params, "request_id": "mcp-req-2"})
    store.close()
