from datetime import datetime, timedelta, timezone

from packages.contracts.events import AgentEvent
from packages.contracts.memories import MemoryRunRequest, MemorySelection
from packages.contracts.sessions import AgentSource, SessionInfo
from packages.contracts.tasks import Task
from services.core.database.store import SQLiteStore
from services.core.memory_engine.engine import MemoryEngine


class FakeLLM:
    config = type("Config", (), {"model": "fake-memory"})()

    def __init__(self):
        self.calls = []

    def complete_json(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "candidates": [
                {
                    "kind": "decision",
                    "scope": "project",
                    "content": "测试记忆：必须保留离线能力。",
                    "reason": "fixture",
                    "evidence": [{"event_id": "unused", "quote": "必须保留离线能力"}],
                }
            ]
        }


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


def test_selection_rejects_invalid_scope_and_bounds(tmp_path):
    import pytest
    store, task_id, session_id, project_id = seed(tmp_path)
    engine = MemoryEngine(store)
    source_id = store.list_sources()[0]["id"]

    unlinked_same_project = store.upsert_session(
        SessionInfo(source_id=source_id, source_session_id="unlinked", project_id=project_id)
    )
    with pytest.raises(ValueError, match="not linked"):
        engine.resolve_selections(task_id, [{"session_id": unlinked_same_project}])

    other_project = store.upsert_project("/tmp/other-project", "other")
    foreign_session = store.upsert_session(
        SessionInfo(source_id=source_id, source_session_id="foreign", project_id=other_project)
    )
    with pytest.raises(ValueError, match="not linked"):
        engine.resolve_selections(task_id, [{"session_id": foreign_session}])
    store.link_task_session(task_id, foreign_session)
    with pytest.raises(ValueError, match="different project"):
        engine.resolve_selections(task_id, [{"session_id": foreign_session}])

    events = store.materialize_session_events(session_id)[0]
    with pytest.raises(ValueError, match="start_event_id"):
        engine.resolve_selections(task_id, [{"session_id": session_id, "start_event_id": "missing-event"}])
    with pytest.raises(ValueError, match="after its end"):
        engine.resolve_selections(
            task_id,
            [{"session_id": session_id, "start_event_id": events[2]["id"], "end_event_id": events[0]["id"]}],
        )
    with pytest.raises(ValueError, match="branch"):
        engine.resolve_selections(
            task_id, [{"session_id": session_id, "branch_event_ids": ["ghost-event"]}]
        )

    manifests = engine.resolve_selections(
        task_id, [{"session_id": session_id, "start_event_id": events[1]["id"]}]
    )
    assert manifests[0]["manifest_version"] == 2
    assert manifests[0]["event_ids"] == [str(event["id"]) for event in events[1:]]
    store.close()


def test_queued_run_uses_frozen_manifest(tmp_path):
    import time
    store, task_id, session_id, _project_id = seed(tmp_path)
    engine = MemoryEngine(store)
    manifests = engine.resolve_selections(task_id, [{"session_id": session_id}])
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s1",
                sequence_no=99,
                timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
                type="user.message",
                actor="user",
                payload={"content": "决定采用图数据库。"},
            )
        ],
    )
    run = engine._queue_run(task_id, manifests, "local", None, False)
    deadline = time.time() + 5
    while run["status"] in {"queued", "running"} and time.time() < deadline:
        time.sleep(0.03)
        run = engine.get_run(run["id"]) or run
    assert run["status"] == "succeeded"
    assert run["progress"]["events"] == 3
    memories = engine.list_memories(task_id=task_id)["items"]
    assert not any("图数据库" in (item.get("content") or "") for item in memories)
    store.close()


def test_manifest_detects_source_change(tmp_path):
    import time
    store, task_id, session_id, _project_id = seed(tmp_path)
    engine = MemoryEngine(store)
    manifests = engine.resolve_selections(task_id, [{"session_id": session_id}])
    event = store.materialize_session_events(session_id)[0][0]
    with store._lock, store.conn:
        store.conn.execute(
            "UPDATE events SET content_text=? WHERE id=?", ("被篡改的内容", event["id"])
        )
    run = engine._queue_run(task_id, manifests, "local", None, False)
    deadline = time.time() + 5
    while run["status"] in {"queued", "running"} and time.time() < deadline:
        time.sleep(0.03)
        run = engine.get_run(run["id"]) or run
    assert run["status"] == "failed"
    assert "SOURCE_CHANGED" in (run.get("error") or "")
    store.close()


def test_remote_retry_requires_fixed_manifest(tmp_path):
    import json
    import pytest
    store, task_id, session_id, _project_id = seed(tmp_path)
    engine = MemoryEngine(store, llm=FakeLLM())
    with store._lock, store.conn:
        store.conn.execute(
            """INSERT INTO memory_runs(id,task_id,selections_json,mode,status,request_id,progress_json,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                "legacy-run",
                task_id,
                json.dumps([{"session_id": session_id}]),
                "remote",
                "failed",
                None,
                "{}",
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
            ),
        )
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        engine.retry_run("legacy-run", remote_allowed=True)
    store.close()


def test_remote_run_stops_after_revocation(tmp_path):
    import time
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/project", "project")
    session_id = store.upsert_session(
        SessionInfo(source_id=source_id, source_session_id="s-revoke", project_id=project_id)
    )
    rows = [
        AgentEvent(
            source="pi",
            source_session_id="s-revoke",
            sequence_no=index,
            timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=index),
            type="user.message",
            actor="user",
            payload={"content": f"必须保留离线能力；第 {index:02d} 轮补充约束。" + "细节" * 30},
        )
        for index in range(60)
    ]
    store.insert_events(session_id, rows)
    task_id = store.create_task(Task(title="撤权", objective="验证撤权", project_id=project_id))
    store.link_task_session(task_id, session_id)

    class RevokingLLM:
        config = type("Config", (), {"model": "fake-revoke"})()

        def __init__(self):
            self.calls = []

        def complete_json(self, **kwargs):
            self.calls.append(kwargs)
            return {"candidates": []}

    llm = RevokingLLM()
    engine = MemoryEngine(store, llm=llm)
    revoked = {"value": False}
    extract_calls = {"count": 0}
    original_extract = engine._remote_extract_segment

    def revoke_after_first(segment, *, task_id):
        extract_calls["count"] += 1
        result = original_extract(segment, task_id=task_id)
        revoked["value"] = True
        return result

    engine._remote_extract_segment = revoke_after_first
    run = engine.create_run(
        MemoryRunRequest(
            task_id=task_id,
            selections=[MemorySelection(session_id=session_id)],
            mode="remote",
        ),
        remote_allowed=lambda: not revoked["value"],
    )
    assert run["status"] == "failed"
    assert "REMOTE_DISABLED" in (run.get("error") or "")
    assert extract_calls["count"] == 1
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


def test_memory_run_estimate_resolves_selections_without_queueing(tmp_path):
    store, task_id, session_id, _project_id = seed(tmp_path)
    engine = MemoryEngine(store)
    events, _coverage = store.materialize_session_events(session_id)
    estimate = engine.estimate_run(
        MemoryRunRequest(
            task_id=task_id,
            selections=[MemorySelection(session_id=session_id, start_event_id=events[1]["id"], end_event_id=events[2]["id"])],
            mode="local",
        )
    )
    assert estimate["mode"] == "local"
    assert estimate["totals"]["events"] == 2
    assert estimate["selections"][0]["event_count"] == 2
    assert estimate["selections"][0]["est_tokens"] > 0
    assert estimate["selections"][0]["sample_texts"]
    with store._lock:
        runs = store.conn.execute("SELECT COUNT(*) AS n FROM memory_runs").fetchone()["n"]
    assert runs == 0
    store.close()


def test_memory_run_estimate_selection_snapshot_detects_drift_and_honors_confirmed_scope(tmp_path):
    import pytest

    from services.core.memory_engine.engine import MemorySelectionError

    store, task_id, session_id, _project_id = seed(tmp_path)
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s1",
                sequence_no=3,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="user.message",
                actor="user",
                payload={"content": "第四条：继续本地搜索"},
            )
        ],
    )
    engine = MemoryEngine(store)
    estimate = engine.estimate_run(
        MemoryRunRequest(task_id=task_id, selections=[MemorySelection(session_id=session_id)])
    )
    assert estimate["selection_id"].startswith("selection_")
    assert estimate["selection_hash"]
    assert estimate["event_count"] == 4
    assert estimate["expires_in"] == 1800

    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s1",
                sequence_no=4,
                timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
                type="user.message",
                actor="user",
                payload={"content": "第五条：预览后新增"},
            )
        ],
    )

    with pytest.raises(MemorySelectionError) as exc:
        engine.create_run(
            MemoryRunRequest(
                task_id=task_id,
                selections=[MemorySelection(session_id=session_id)],
                selection_id=estimate["selection_id"],
                selection_hash=estimate["selection_hash"],
            )
        )
    assert exc.value.code == "SOURCE_CHANGED"
    assert exc.value.details["preview_event_count"] == 4
    assert exc.value.details["current_event_count"] == 5
    assert exc.value.details["can_continue_confirmed"] is True

    confirmed = engine.create_run(
        MemoryRunRequest(
            task_id=task_id,
            selections=[MemorySelection(session_id=session_id)],
            selection_id=estimate["selection_id"],
            selection_hash=estimate["selection_hash"],
            use_confirmed_selection=True,
        )
    )
    assert confirmed["status"] == "succeeded"
    assert confirmed["progress"]["events"] == 4

    fresh = engine.estimate_run(
        MemoryRunRequest(task_id=task_id, selections=[MemorySelection(session_id=session_id)])
    )
    assert fresh["selection_id"] != estimate["selection_id"]
    assert fresh["event_count"] == 5
    rerun = engine.create_run(
        MemoryRunRequest(
            task_id=task_id,
            selections=[MemorySelection(session_id=session_id)],
            selection_id=fresh["selection_id"],
            selection_hash=fresh["selection_hash"],
        )
    )
    assert rerun["status"] == "succeeded"
    assert rerun["progress"]["events"] == 5
    store.close()


def test_completed_run_progress_reports_total_batches(tmp_path):
    store, task_id, session_id, _project_id = seed(tmp_path)
    _engine, run = run_extraction(store, task_id, session_id)
    assert run["status"] == "succeeded"
    progress = run["progress"]
    assert progress["total_batches"] >= 1
    assert progress["batches"] == progress["total_batches"]
    store.close()


def test_changed_selection_cannot_reuse_confirmed_preview(tmp_path):
    import pytest
    from services.core.memory_engine.engine import MemorySelectionError

    store, task, session, _ = seed(tmp_path)
    engine = MemoryEngine(store)
    request = MemoryRunRequest(task_id=task, mode="remote", selections=[MemorySelection(session_id=session)])
    preview = engine.estimate_run(request)
    request.selection_id = preview["selection_id"]
    request.selection_hash = preview["selection_hash"]
    request.selections[0].end_event_id = store.session_events(session)[0]["id"]
    for confirmed in (True, False):
        request.use_confirmed_selection = confirmed
        with pytest.raises(MemorySelectionError) as error:
            engine.start_run(request, remote_allowed=True)
        assert error.value.code == "SELECTION_CHANGED"
    assert store.conn.execute("SELECT count(*) FROM memory_runs").fetchone()[0] == 0
    store.close()
