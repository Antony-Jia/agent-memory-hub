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
