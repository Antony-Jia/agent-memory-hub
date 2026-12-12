from datetime import datetime, timedelta, timezone

from packages.contracts.events import AgentEvent
from packages.contracts.sessions import AgentSource, SessionInfo
from packages.contracts.tasks import Task
from services.core.context_engine.engine import ContextEngine
from services.core.database.store import SQLiteStore


def seed_events(tmp_path, count=1001):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="long", title="long"))
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    events = []
    for index in range(count):
        text = "普通进展"
        if index == 0:
            text = "决定采用远程搜索"
        elif index == 499:
            text = "必须保留离线能力"
        elif index == count - 1:
            text = "取消远程搜索，改为本地搜索"
        events.append(
            AgentEvent(
                id=f"event-{index:05d}",
                source="pi",
                source_session_id="long",
                source_event_id=f"source-{index:05d}",
                sequence_no=index,
                timestamp=base + timedelta(seconds=index % 10),
                type="user.message",
                actor="user",
                payload={"content": text},
            )
        )
    store.insert_events(session_id, events)
    task_id = store.create_task(Task(title="搜索接手", objective="接手本地搜索"))
    store.link_task_session(task_id, session_id)
    return store, task_id, session_id


def test_long_history_is_fully_processed_and_final_revision_wins(tmp_path):
    store, task_id, _session_id = seed_events(tmp_path)
    package = ContextEngine(store).build_package(task_id, use_llm=False)
    assert package.coverage["event_count"] == 1001
    assert package.coverage["complete"] is True
    assert "必须保留离线能力" in package.constraints
    assert package.decisions == ["取消远程搜索，改为本地搜索"]
    assert "决定采用远程搜索" not in package.decisions
    superseded = [item for item in package.conflicts if item["type"] == "superseded-decision"]
    assert superseded and superseded[0]["text"] == "决定采用远程搜索"
    store.close()


def test_session_event_cursor_is_stable_for_duplicate_sequence_and_timestamp(tmp_path):
    store, _task_id, session_id = seed_events(tmp_path)
    ids = []
    cursor = None
    while True:
        page = store.get_session_events_page(session_id, cursor=cursor, limit=200)
        ids.extend(item["id"] for item in page["items"])
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break
    assert len(ids) == 1001
    assert len(set(ids)) == 1001
    around = store.get_session_events_page(session_id, around_event_id="event-00500", limit=2)
    assert [item["id"] for item in around["items"]] == ["event-00500", "event-00501"]
    store.close()


def test_branch_view_has_no_legacy_ten_thousand_cap(tmp_path):
    count = 10001
    store, _task_id, session_id = seed_events(tmp_path, count=count)
    events, coverage = store.materialize_session_events(session_id)
    assert coverage["event_count"] == count
    assert len(events) == count
    store.close()
