import shutil

from packages.contracts.sessions import AgentSource
from services.core.collector.service import CollectorService
from services.core.database.store import SQLiteStore


def test_collector_imports_pi_history_incrementally(tmp_path):
    root = tmp_path / "pi-sessions"
    root.mkdir()
    fixture = root / "session001.jsonl"
    shutil.copy("tests/fixtures/pi/session001.jsonl", fixture)
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path=str(root)))
    collector = CollectorService(store)
    first = collector.sync_source(source_id)
    assert first["inserted"] == 7
    assert first["errors"] == 0
    second = collector.sync_source(source_id)
    assert second["inserted"] == 0
    with fixture.open("a", encoding="utf-8") as handle:
        handle.write('{"id":"e6","parentId":"e5","type":"message","timestamp":"2026-12-09T10:00:06Z","message":{"role":"user","content":"继续测试增量同步"}}\n')
    third = collector.sync_source(source_id)
    assert third["inserted"] == 1
    sessions = store.list_sessions()
    assert len(sessions) == 1
    assert sessions[0]["source_session_id"] == "s1"
    assert store.search_events("增量同步")
    events = store.session_events(sessions[0]["id"])
    assert max(event["sequence_no"] for event in events) == 6
    assert sessions[0]["active_branch_id"]
    store.close()


def test_title_skips_agent_instructions_and_near_duplicates_are_removed():
    from datetime import datetime, timezone
    from packages.contracts.events import AgentEvent
    from services.core.collector.service import _dedupe_near_duplicate_events, _meaningful_user_title

    def event(sequence, text, seconds=0, raw_type=None):
        return AgentEvent(
            source="codex",
            source_session_id="s",
            source_event_id=f"e{sequence}",
            sequence_no=sequence,
            timestamp=datetime(2026, 1, 1, 0, 0, seconds, tzinfo=timezone.utc),
            type="user.message",
            actor="user",
            payload={"extracted_text": text, "raw": {"type": raw_type} if raw_type else {}},
        )

    events = [
        event(1, "# AGENTS.md instructions\n\n<INSTRUCTIONS>hidden setup</INSTRUCTIONS>"),
        event(2, "真正的任务", raw_type="response_item"),
        event(3, "真正的任务", seconds=1, raw_type="event_msg"),
    ]
    assert _meaningful_user_title(events) == "真正的任务"
    deduped = _dedupe_near_duplicate_events(events)
    assert [item.sequence_no for item in deduped] == [1, 2]
