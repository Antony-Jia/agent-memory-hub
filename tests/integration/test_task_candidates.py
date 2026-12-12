from datetime import datetime, timezone

from packages.contracts.events import AgentEvent
from packages.contracts.sessions import AgentSource, SessionInfo
from packages.contracts.tasks import Task
from services.core.database.store import SQLiteStore
from services.core.task_engine.engine import TaskEngine


def make_session(store, source_id, source_session_id, title, project_id=None, text=""):
    session_id = store.upsert_session(
        SessionInfo(source_id=source_id, source_session_id=source_session_id, title=title, project_id=project_id)
    )
    if text:
        store.insert_events(
            session_id,
            [
                AgentEvent(
                    source="pi",
                    source_session_id=source_session_id,
                    timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    type="user.message",
                    actor="user",
                    payload={"content": text},
                )
            ],
        )
    return session_id


def test_candidates_are_project_scored_ignore_persistent_and_cross_project_isolated(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_a = store.upsert_project("/tmp/a", "project-a")
    project_b = store.upsert_project("/tmp/b", "project-b")
    matching = make_session(store, source_id, "s-a", "本地搜索索引接手", project_a, "用户要求继续做本地搜索索引，必须离线可用")
    unrelated_same_repo = make_session(store, source_id, "s-noise", "完全无关的报表样式", project_a, "修改按钮颜色")
    other_project = make_session(store, source_id, "s-b", "本地搜索索引接手", project_b, "用户要求继续做本地搜索索引")
    task_id = store.create_task(Task(title="本地搜索索引", objective="继续实现本地搜索索引并保留离线能力", project_id=project_a))
    engine = TaskEngine(store)
    result = engine.candidates_for_task(task_id)
    ids = [item["session"]["id"] for item in result["items"]]
    assert matching in ids
    assert other_project not in ids
    assert unrelated_same_repo not in ids
    top = next(item for item in result["items"] if item["session"]["id"] == matching)
    assert top["confidence"] >= 0.45
    assert top["reasons"]
    engine.review_candidate(task_id, matching, "ignore")
    assert matching not in [item["session"]["id"] for item in engine.candidates_for_task(task_id)["items"]]
    engine.review_candidate(task_id, matching, "reset")
    assert matching in [item["session"]["id"] for item in engine.candidates_for_task(task_id)["items"]]
    engine.review_candidate(task_id, matching, "link")
    assert matching in [item["id"] for item in store.get_task(task_id)["sessions"]]
    engine.review_candidate(task_id, matching, "reset")
    assert matching not in [item["id"] for item in store.get_task(task_id)["sessions"]]
    store.close()


def test_explicit_task_marker_still_wins(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    task_id = store.create_task(Task(title="A", objective="B"))
    session_id = store.upsert_session(
        SessionInfo(source_id=source_id, source_session_id="explicit", title=f"继续 amh-task:{task_id}", source_metadata={"note": f"amh-task:{task_id}"})
    )
    session = store.get_session(session_id)
    candidate = TaskEngine(store).candidate_links(session, [store.get_task(task_id)])[0]
    assert candidate["confidence"] >= 0.99
    assert "显式任务 ID" in candidate["reasons"]
    store.close()
