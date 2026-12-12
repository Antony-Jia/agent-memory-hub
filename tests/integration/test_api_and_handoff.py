from datetime import datetime, timezone

from fastapi.testclient import TestClient

from packages.contracts.events import AgentEvent
from packages.contracts.sessions import AgentSource, SessionInfo
from packages.contracts.tasks import Task
from services.core.api.main import create_app
from services.core.context_engine.engine import ContextEngine
from services.core.database.store import SQLiteStore


def seed(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s1", title="实现 HR SQL Agent"))
    events = [
        AgentEvent(
            source="pi",
            source_session_id="s1",
            timestamp=datetime(2026, 12, 9, tzinfo=timezone.utc),
            type="assistant.message",
            actor="assistant",
            payload={"content": "已完成数据库查询模块。还需要完成 SQL 枚举识别。决定采用 SQLite。"},
        ),
        AgentEvent(
            source="pi",
            source_session_id="s1",
            timestamp=datetime(2026, 12, 9, tzinfo=timezone.utc),
            type="file.write",
            actor="assistant",
            tool_name="write_file",
            payload={"path": "/tmp/project/query.py", "content": "code"},
        ),
    ]
    store.insert_events(session_id, events)
    task_id = store.create_task(Task(title="HR SQL Agent", objective="实现自然语言到 SQL"))
    store.link_task_session(task_id, session_id)
    return store, task_id, session_id


def test_context_handoff_contains_sections(tmp_path):
    store, task_id, _ = seed(tmp_path)
    engine = ContextEngine(store)
    record = engine.create_handoff(task_id, target_agent="codex")
    assert record.id
    assert record.package_version == 2
    assert record.content_json["version"] == 2
    assert record.content_json["budget"]["actual_tokens"] > 0
    assert "数据库查询模块" in record.content_markdown
    assert "SQL 枚举识别" in record.content_markdown
    assert "/tmp/project/query.py" in record.content_markdown
    assert "pi --session" in record.content_markdown
    store.close()


def test_periodic_checkpoint_is_not_duplicated_immediately(tmp_path):
    store, task_id, _ = seed(tmp_path)
    engine = ContextEngine(store)
    first = engine.create_periodic_checkpoints()
    second = engine.create_periodic_checkpoints()
    assert len(first) == 1
    assert second == []
    assert first[0].task_id == task_id
    store.close()


def test_api_core_endpoints(tmp_path):
    store, task_id, session_id = seed(tmp_path)
    client = TestClient(create_app(store, auth_enabled=False))
    assert client.get("/api/v1/health").json()["ok"] is True
    assert client.get("/api/v1/sources").status_code == 200
    sessions = client.get("/api/v1/sessions").json()
    assert sessions[0]["id"] == session_id
    events = client.get("/api/v1/events", params={"session_id": session_id}).json()
    assert len(events) == 2
    assert len(client.get("/api/v1/events", params={"provider": "pi"}).json()) == 2
    assert len(client.get("/api/v1/events", params={"provider": "codex"}).json()) == 0
    assert len(client.get("/api/v1/events", params={"task_id": task_id}).json()) == 2
    assert len(client.get("/api/v1/events", params={"day": "2026-12-09"}).json()) == 2
    assert len(client.get("/api/v1/events", params={"event_type": "file.write"}).json()) == 1
    assert client.get("/api/v1/search", params={"q": "数据库"}).json()["results"]
    updated = client.patch(f"/api/v1/tasks/{task_id}", json={"status": "completed"}).json()
    assert updated["status"] == "completed"
    handoff = client.post(f"/api/v1/tasks/{task_id}/handoff", json={}).json()
    assert handoff["content_markdown"]
    assert client.get("/api/v1/reports/daily").json()["markdown"]
    assert client.get("/api/v1/reports/usage").status_code == 200
    artifacts = client.get("/api/v1/artifacts", params={"task_id": task_id}).json()
    assert artifacts[0]["path"] == "/tmp/project/query.py"
    branches = client.get(f"/api/v1/sessions/{session_id}/branches").json()
    assert branches["nodes"]
    store.close()


def test_memory_run_api_is_asynchronous_and_pollable(tmp_path):
    import time
    store, task_id, session_id = seed(tmp_path)
    client = TestClient(create_app(store, auth_enabled=False))
    response = client.post(
        "/api/v1/memory-runs",
        json={"task_id": task_id, "selections": [{"session_id": session_id}], "mode": "local", "request_id": "api-run-1"},
    )
    assert response.status_code == 202
    initial = response.json()
    assert initial["id"]
    assert initial["status"] in {"queued", "running", "succeeded", "partial"}
    deadline = time.time() + 5
    current = initial
    while current["status"] in {"queued", "running"} and time.time() < deadline:
        time.sleep(0.03)
        current = client.get(f"/api/v1/memory-runs/{initial['id']}").json()
    assert current["status"] == "succeeded"
    replay = client.post(
        "/api/v1/memory-runs",
        json={"task_id": task_id, "selections": [{"session_id": session_id}], "mode": "local", "request_id": "api-run-1"},
    ).json()
    assert replay["id"] == initial["id"]
    store.close()


def test_remote_handoff_requires_project_policy(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    monkeypatch.setenv("opencode_api_key", "")
    store, _task_id, session_id = seed(tmp_path)
    project_id = store.upsert_project("/tmp/policy-project", "policy-project")
    task_id = store.create_task(Task(title="授权任务", objective="验证远程授权", project_id=project_id))
    store.link_task_session(task_id, session_id)
    client = TestClient(create_app(store, auth_enabled=False))
    denied = client.post(f"/api/v1/tasks/{task_id}/handoff", json={"use_llm": True})
    assert denied.status_code == 403
    assert "REMOTE_DISABLED" in str(denied.json()["detail"])
    store.set_setting("project_policies", {project_id: {"allow_remote": True}})
    allowed = client.post(f"/api/v1/tasks/{task_id}/handoff", json={"use_llm": True})
    assert allowed.status_code == 200
    store.close()


class FakeSectionsLLM:
    config = type("Config", (), {"model": "fake-sections"})()

    def __init__(self):
        self.calls = []

    def complete_json(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "completed": ["模型总结：数据库查询模块已完成"],
            "decisions": [],
            "constraints": [],
            "failed_attempts": [],
            "pending": [],
            "recommended_next_action": "继续实现 SQL 枚举识别。",
        }


def test_request_id_dedup_and_restart_recovery(tmp_path):
    store, task_id, session_id = seed(tmp_path)
    app = create_app(store, auth_enabled=False)
    client = TestClient(app)

    body = {"request_id": "handoff-req-1", "target_agent": "pi"}
    first = client.post(f"/api/v1/tasks/{task_id}/handoff", json=body)
    second = client.post(f"/api/v1/tasks/{task_id}/handoff", json=body)
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    conflict = client.post(f"/api/v1/tasks/{task_id}/handoff", json={"request_id": "handoff-req-1", "target_agent": "codex"})
    assert conflict.status_code == 409

    memory_body = {
        "scope": "task",
        "scope_id": task_id,
        "kind": "decision",
        "subject": "搜索",
        "content": "必须保留离线能力",
        "request_id": "mem-req-1",
    }
    created = client.post("/api/v1/memories", json=memory_body)
    repeated = client.post("/api/v1/memories", json=memory_body)
    assert created.status_code == 201 and repeated.status_code == 201
    assert created.json()["id"] == repeated.json()["id"]
    changed = client.post("/api/v1/memories", json={**memory_body, "content": "不同的内容"})
    assert changed.status_code == 409

    run_body = {
        "task_id": task_id,
        "selections": [{"session_id": session_id}],
        "mode": "local",
        "request_id": "run-req-1",
    }
    run_first = client.post("/api/v1/memory-runs", json=run_body)
    run_second = client.post("/api/v1/memory-runs", json=run_body)
    assert run_first.status_code == 202 and run_second.status_code == 202
    assert run_first.json()["id"] == run_second.json()["id"]
    run_conflict = client.post("/api/v1/memory-runs", json={**run_body, "selections": []})
    assert run_conflict.status_code == 409

    with store._lock, store.conn:
        store.conn.execute(
            """INSERT INTO memory_runs(id,task_id,selections_json,mode,status,request_id,progress_json,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            ("stuck-run", task_id, "[]", "local", "running", None, "{}", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
        )
    restarted = TestClient(create_app(store, auth_enabled=False))
    recovered = restarted.get("/api/v1/memory-runs/stuck-run")
    assert recovered.status_code == 200
    assert recovered.json()["status"] == "failed"
    assert "interrupted" in (recovered.json().get("error") or "")
    store.close()


def test_claim_request_key_states(tmp_path):
    import pytest

    from services.core.database.store import SQLiteStore

    store = SQLiteStore(tmp_path / "amh.db")
    state, _row = store.claim_request_key("op", "req-1", "hash-1")
    assert state == "reserved"
    state, _row = store.claim_request_key("op", "req-1", "hash-1")
    assert state == "in_flight"
    with pytest.raises(ValueError, match="REVISION_CONFLICT"):
        store.claim_request_key("op", "req-1", "hash-2")
    store.save_request_key("op", "req-1", "hash-1", "result-1")
    state, row = store.claim_request_key("op", "req-1", "hash-1")
    assert state == "existing"
    assert row["result_id"] == "result-1"
    store.release_request_key("op", "req-1")
    state, row = store.claim_request_key("op", "req-1", "hash-1")
    assert state == "existing"
    store.close()


def test_remote_handoff_is_opt_in_and_policy_gated(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    store, _task_id, session_id = seed(tmp_path)
    project_id = store.upsert_project("/tmp/remote-project", "remote-project")
    task_id = store.create_task(Task(title="远程任务", objective="验证远程授权", project_id=project_id))
    store.link_task_session(task_id, session_id)
    app = create_app(store, auth_enabled=False)
    fake = FakeSectionsLLM()
    app.state.context_engine.llm = fake
    client = TestClient(app)

    omitted = client.post(f"/api/v1/tasks/{task_id}/handoff", json={})
    assert omitted.status_code == 200
    assert fake.calls == []
    assert omitted.json()["content_json"]["generation"]["extractor"] == "local-rules"

    legacy_null = client.post(f"/api/v1/tasks/{task_id}/handoff", json={"use_llm": None})
    assert legacy_null.status_code == 200
    assert fake.calls == []

    denied = client.post(f"/api/v1/tasks/{task_id}/handoff", json={"use_llm": True})
    assert denied.status_code == 403
    assert "REMOTE_DISABLED" in str(denied.json()["detail"])
    assert fake.calls == []

    store.set_setting("project_policies", {project_id: {"allow_remote": True}})
    allowed = client.post(f"/api/v1/tasks/{task_id}/handoff", json={"use_llm": True})
    assert allowed.status_code == 200
    assert fake.calls
    assert allowed.json()["content_json"]["generation"]["extractor"] == "opencode"
    store.close()


def test_commit_context_rolls_back_handoff_when_attach_fails(tmp_path, monkeypatch):
    store, task_id, _session_id = seed(tmp_path)
    app = create_app(store, auth_enabled=False)
    client = TestClient(app, raise_server_exceptions=False)
    preview = client.post("/api/v1/contexts/preview", json={"task_id": task_id, "budget_tokens": 8000}).json()
    body = {
        "preview_id": preview["preview_id"],
        "input_hash": preview["input_hash"],
        "content_hash": preview["content_hash"],
        "request_id": "commit-atomic-attach",
    }
    original = store.attach_handoff_input

    def boom(*args, **kwargs):
        raise RuntimeError("injected attach failure")

    monkeypatch.setattr(store, "attach_handoff_input", boom)
    first = client.post("/api/v1/contexts/commit", json=body)
    assert first.status_code == 500
    assert store.list_handoffs(task_id=task_id) == []
    monkeypatch.setattr(store, "attach_handoff_input", original)
    second = client.post("/api/v1/contexts/commit", json=body)
    assert second.status_code == 201
    assert len(store.list_handoffs(task_id=task_id)) == 1
    store.close()


def test_commit_context_rolls_back_handoff_and_inputs_when_request_key_fails(tmp_path, monkeypatch):
    store, task_id, _session_id = seed(tmp_path)
    app = create_app(store, auth_enabled=False)
    client = TestClient(app, raise_server_exceptions=False)
    preview = client.post("/api/v1/contexts/preview", json={"task_id": task_id, "budget_tokens": 8000}).json()
    body = {
        "preview_id": preview["preview_id"],
        "input_hash": preview["input_hash"],
        "content_hash": preview["content_hash"],
        "request_id": "commit-atomic-key",
    }
    original = store.save_request_key

    def boom(*args, **kwargs):
        raise RuntimeError("injected request key failure")

    monkeypatch.setattr(store, "save_request_key", boom)
    first = client.post("/api/v1/contexts/commit", json=body)
    assert first.status_code == 500
    assert store.list_handoffs(task_id=task_id) == []
    with store._lock:
        assert store.conn.execute("SELECT COUNT(*) n FROM handoff_inputs").fetchone()["n"] == 0
    monkeypatch.setattr(store, "save_request_key", original)
    second = client.post("/api/v1/contexts/commit", json=body)
    assert second.status_code == 201
    assert len(store.list_handoffs(task_id=task_id)) == 1
    with store._lock:
        assert store.conn.execute("SELECT COUNT(*) n FROM handoff_inputs").fetchone()["n"] == 1
    store.close()


def test_remote_memory_run_via_api_requires_confirmed_preview_selection(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/remote-mem", "remote-mem")
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s-remote", project_id=project_id))
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s-remote",
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="user.message",
                actor="user",
                payload={"content": "必须保留离线能力"},
            )
        ],
    )
    task_id = store.create_task(Task(title="远程记忆", objective="验证远程提取预览", project_id=project_id))
    store.link_task_session(task_id, session_id)
    store.set_setting("project_policies", {project_id: {"allow_remote": True}})
    app = create_app(store, auth_enabled=False)
    from unittest.mock import Mock
    app.state.memory_engine.llm = Mock()
    app.state.memory_engine.llm.config.model = "mock-model"
    app.state.memory_engine.llm.complete_json.return_value = {"candidates": []}
    client = TestClient(app)

    denied = client.post(
        "/api/v1/memory-runs",
        json={"task_id": task_id, "selections": [{"session_id": session_id}], "mode": "remote"},
    )
    assert denied.status_code == 422
    assert denied.json()["detail"]["code"] == "SELECTION_PREVIEW_REQUIRED"

    estimate = client.post(
        "/api/v1/memory-runs/estimate",
        json={"task_id": task_id, "selections": [{"session_id": session_id}], "mode": "remote"},
    )
    assert estimate.status_code == 200
    preview = estimate.json()
    assert preview["selection_id"] and preview["selection_hash"]

    accepted = client.post(
        "/api/v1/memory-runs",
        json={
            "task_id": task_id,
            "selections": [{"session_id": session_id}],
            "mode": "remote",
            "selection_id": preview["selection_id"],
            "selection_hash": preview["selection_hash"],
        },
    )
    assert accepted.status_code == 202
    run_id = accepted.json()["id"]
    app.state.memory_engine.shutdown()
    assert app.state.memory_engine.get_run(run_id)["status"] in {"succeeded", "cancelled"}
    store.close()


def test_create_handoff_releases_request_key_on_unexpected_error(tmp_path, monkeypatch):
    store, task_id, _session_id = seed(tmp_path)
    app = create_app(store, auth_enabled=False)
    engine = app.state.context_engine
    original = engine.create_handoff

    def boom(*args, **kwargs):
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr(engine, "create_handoff", boom)
    client = TestClient(app, raise_server_exceptions=False)
    first = client.post(f"/api/v1/tasks/{task_id}/handoff", json={"request_id": "req-unexpected"})
    assert first.status_code == 500
    monkeypatch.setattr(engine, "create_handoff", original)
    retry = client.post(f"/api/v1/tasks/{task_id}/handoff", json={"request_id": "req-unexpected"})
    assert retry.status_code == 200
    assert retry.json()["id"]
    store.close()


def test_policy_update_invalidates_cached_context_previews(tmp_path):
    store, task_id, _session_id = seed(tmp_path)
    app = create_app(store, auth_enabled=False)
    client = TestClient(app)
    preview = client.post("/api/v1/contexts/preview", json={"task_id": task_id, "budget_tokens": 8000}).json()
    assert preview["preview_id"]
    assert app.state.previews.cache_stats()["entries"] == 1
    response = client.put("/api/v1/settings/policies", json={"project_policies": {"*": {"allow_remote": True}}})
    assert response.status_code == 200
    assert app.state.previews.cache_stats()["entries"] == 0
    commit = client.post(
        "/api/v1/contexts/commit",
        json={"preview_id": preview["preview_id"], "input_hash": preview["input_hash"], "content_hash": preview["content_hash"]},
    )
    assert commit.status_code == 409
    store.close()
