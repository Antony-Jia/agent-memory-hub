import json

from packages.contracts.sessions import AgentSource
from services.core.collector.service import CollectorService
from services.core.database.store import SQLiteStore


def valid(event_id):
    return {
        "id": event_id,
        "session_id": "s-gap",
        "type": "message",
        "timestamp": "2026-12-09T10:00:00Z",
        "message": {"role": "user", "content": "测试"},
    }


def test_invalid_lines_do_not_shift_event_sequences(tmp_path):
    root = tmp_path / "pi"
    root.mkdir()
    path = root / "session.jsonl"
    path.write_text(json.dumps(valid("e1")) + "\nnot-json\n" + json.dumps(valid("e2")) + "\n", encoding="utf-8")
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path=str(root)))
    result = CollectorService(store).sync_source(source_id)
    assert result["errors"] == 1
    session = store.get_session_by_source_session_id(source_id, "s-gap")
    events = store.session_events(session["id"])
    assert [event["sequence_no"] for event in events] == [0, 2]
    assert events[-1]["source_ref"].endswith(":3")
    store.close()
