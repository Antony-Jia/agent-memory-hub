from datetime import datetime, timezone

from packages.contracts.events import AgentEvent
from packages.contracts.memories import MemoryRunRequest, MemorySelection
from packages.contracts.sessions import AgentSource, SessionInfo
from packages.contracts.tasks import Task
from services.core.database.store import SQLiteStore
from services.core.memory_engine.engine import MemoryEngine


def seed(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/project", "project")
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s1", project_id=project_id, title="搜索"))
    rows = [
        AgentEvent(
            source="pi",
            source_session_id="s1",
            sequence_no=index,
            timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
            type="user.message",
            actor="user",
            payload={"content": text},
        )
        for index, text in enumerate(["决定采用远程搜索", "必须保留离线能力", "取消远程搜索，改为本地搜索"])
    ]
    store.insert_events(session_id, rows)
    task_id = store.create_task(Task(title="搜索", objective="接手搜索", project_id=project_id))
    store.link_task_session(task_id, session_id)
    return store, task_id, session_id, project_id


def run_extraction(store, task_id, session_id):
    engine = MemoryEngine(store)
    return engine, engine.create_run(MemoryRunRequest(task_id=task_id, selections=[MemorySelection(session_id=session_id)]))


def test_memory_extraction_is_incrementally_reused_and_conflict_can_be_superseded(tmp_path):
    store, task_id, session_id, project_id = seed(tmp_path)
    engine, first = run_extraction(store, task_id, session_id)
    assert first["status"] == "succeeded"
    assert first["progress"]["new_memories"] == 3
    second = engine.create_run(MemoryRunRequest(task_id=task_id, selections=[MemorySelection(session_id=session_id)]))
    assert second["progress"]["new_memories"] == 0
    assert second["progress"]["reused_batches"] >= 1
    memories = engine.list_memories(task_id=task_id)["items"]
    decisions = [item for item in memories if item["kind"] == "decision"]
    assert len(decisions) == 2
    for memory in memories:
        engine.review_memory(memory["id"], action="confirm", expected_revision=memory["current_revision"])
    effective = engine.effective_memories(task_id=task_id, project_id=project_id)
    assert [item["content"] for item in effective] == ["必须保留离线能力"]
    new = next(item for item in decisions if "本地搜索" in item["content"])
    old = next(item for item in decisions if "远程搜索" in item["content"] and "本地搜索" not in item["content"])
    reviewed = engine.review_memory(new["id"], action="supersede", expected_revision=new["current_revision"], related_ids=[old["id"]])
    assert reviewed["state"] == "confirmed"
    assert engine.get_memory(old["id"])["state"] == "superseded"
    effective = engine.effective_memories(task_id=task_id, project_id=project_id)
    assert "取消远程搜索，改为本地搜索" in [item["content"] for item in effective]
    assert "决定采用远程搜索" not in [item["content"] for item in effective]
    store.close()


def test_manual_memory_revision_and_fake_evidence_is_not_accepted(tmp_path):
    store, task_id, session_id, project_id = seed(tmp_path)
    engine = MemoryEngine(store)
    memory = engine.create_memory(
        scope="project",
        scope_id=project_id,
        kind="fact",
        subject="database.backend",
        content="项目使用 SQLite",
        evidence=[{"session_id": session_id, "event_id": "fake-event", "role": "user", "quote": "伪造来源"}],
    )
    assert memory["evidence"] == []
    import pytest
    with pytest.raises(ValueError, match="evidence"):
        engine.review_memory(memory["id"], action="confirm", expected_revision=1)
    edited = engine.patch_memory(memory["id"], {"content": "项目使用 SQLite WAL"})
    assert edited["current_revision"] == 2
    assert edited["state"] == "candidate"
    assert engine.get_memory(memory["id"], revision=1)["stale"] is True
    store.close()


def test_memory_run_can_cancel_and_retry_with_successful_batch_reuse(tmp_path, monkeypatch):
    import threading
    import time

    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/project", "project")
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s-cancel", project_id=project_id))
    rows = []
    for index in range(60):
        text = f"必须保留离线能力；第 {index:02d} 轮补充约束。" + "细节" * 30
        rows.append(
            AgentEvent(
                source="pi",
                source_session_id="s-cancel",
                sequence_no=index,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="user.message",
                actor="user",
                payload={"content": text},
            )
        )
    store.insert_events(session_id, rows)
    task_id = store.create_task(Task(title="取消续跑", objective="验证取消续跑", project_id=project_id))
    store.link_task_session(task_id, session_id)
    engine = MemoryEngine(store)
    original_extract = engine.extract_from_events

    def slow_extract(events):
        time.sleep(0.03)
        return original_extract(events)

    monkeypatch.setattr(engine, "extract_from_events", slow_extract)
    request = MemoryRunRequest(task_id=task_id, selections=[MemorySelection(session_id=session_id)])
    outcome = {}

    def run():
        outcome["run"] = engine.create_run(request)

    thread = threading.Thread(target=run)
    thread.start()
    time.sleep(0.04)
    engine.cancel_run(outcome.get("run", {}).get("id") or engine_retry_id(store, task_id))
    thread.join(timeout=5)
    assert not thread.is_alive()
    run = outcome["run"]
    assert run["status"] == "cancelled"
    assert len(run["batches"]) >= 1
    retried = engine.retry_run(run["id"])
    deadline = time.time() + 5
    while retried["status"] in {"queued", "running"} and time.time() < deadline:
        time.sleep(0.03)
        retried = engine.get_run(retried["id"]) or retried
    assert retried["status"] == "succeeded"
    assert retried["progress"]["reused_batches"] >= 1
    store.close()


def engine_retry_id(store, task_id):
    # The run id is known synchronously only inside create_run; for the small
    # cancellation window, look up the latest run for this task through the DB.
    row = store.conn.execute("SELECT id FROM memory_runs WHERE task_id=? ORDER BY created_at DESC LIMIT 1", (task_id,)).fetchone()
    return row["id"]


def test_remote_memory_extraction_validates_model_evidence_and_reuses_successful_batches(tmp_path):
    class FakeLLM:
        config = type("Config", (), {"model": "fake-memory-model"})()

        def __init__(self):
            self.calls = []

        def complete_json(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "candidates": [
                    {
                        "kind": "decision",
                        "content": "搜索仅使用本地索引",
                        "state": "confirmed",
                        "scope": "global",
                        "evidence": [
                            {"event_id": rows[2].id, "quote": "取消远程搜索，改为本地搜索"},
                            {"event_id": "fake-event", "quote": "伪造引用"},
                        ],
                    }
                ]
            }

    store, task_id, session_id, _project_id = seed(tmp_path)
    rows = [
        type("Row", (), {"id": event_id}) for event_id in [
            store.materialize_session_events(session_id)[0][index]["id"] for index in range(3)
        ]
    ]
    llm = FakeLLM()
    engine = MemoryEngine(store, llm=llm)
    request = MemoryRunRequest(task_id=task_id, selections=[MemorySelection(session_id=session_id)], mode="remote")
    run = engine.create_run(request, remote_allowed=True)
    assert run["status"] == "succeeded"
    assert len(llm.calls) == 1
    memories = engine.list_memories(task_id=task_id)["items"]
    assert [item["content"] for item in memories] == ["搜索仅使用本地索引"]
    memory = memories[0]
    assert memory["state"] == "candidate"
    assert memory["scope"] != "global"
    assert len(memory["evidence"]) == 1
    assert memory["evidence"][0]["event_id"] != "fake-event"
    second = engine.create_run(request, remote_allowed=True)
    assert second["progress"]["reused_batches"] >= 1
    assert len(llm.calls) == 1
    store.close()


def test_remote_memory_extraction_requires_authorization(tmp_path):
    store, task_id, session_id, _project_id = seed(tmp_path)
    engine = MemoryEngine(store, llm=object())
    import pytest
    with pytest.raises(PermissionError, match="REMOTE_DISABLED"):
        engine.create_run(MemoryRunRequest(task_id=task_id, selections=[MemorySelection(session_id=session_id)], mode="remote"), remote_allowed=False)
    store.close()


def test_expired_memory_transitions_out_of_active_state(tmp_path):
    store, task_id, _session_id, project_id = seed(tmp_path)
    engine = MemoryEngine(store)
    memory = engine.create_memory(scope="project", scope_id=project_id, kind="constraint", subject="离线", content="必须保留离线能力", evidence=[], expires_at="2020-01-01")
    engine.review_memory(memory["id"], action="reject", expected_revision=1)
    # Reopen then confirm is not possible without evidence; use a manual confirmed row
    # transition path through patch/reopen keeps this test focused on expiry state.
    engine.patch_memory(memory["id"], {"content": "必须保留离线能力", "evidence": []})
    with store._lock, store.conn:
        store.conn.execute("UPDATE memories SET state='confirmed' WHERE id=?", (memory["id"],))
    fetched = engine.get_memory(memory["id"])
    assert fetched["state"] == "expired"
    assert engine.list_memories(project_id=project_id, state="expired")["items"]
    store.close()


def test_memory_confirmation_rejects_quote_not_present_in_source_event(tmp_path):
    store, task_id, session_id, project_id = seed(tmp_path)
    engine = MemoryEngine(store)
    event = store.materialize_session_events(session_id)[0][0]
    memory = engine.create_memory(
        scope="project",
        scope_id=project_id,
        kind="constraint",
        subject="离线",
        content="必须保留离线能力",
        evidence=[{"session_id": session_id, "event_id": event["id"], "role": "user", "quote": "这段原文不存在"}],
    )
    assert memory["evidence"] == []
    import pytest
    with pytest.raises(ValueError, match="evidence"):
        engine.review_memory(memory["id"], action="confirm", expected_revision=1)
    store.close()
