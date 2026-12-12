import json
import os

from packages.contracts.sessions import AgentSource
from services.core.collector.service import CollectorService
from services.core.database.store import SQLiteStore


def record(session_id, event_id):
    return {
        "id": event_id,
        "session_id": session_id,
        "type": "message",
        "timestamp": "2026-12-09T10:00:00Z",
        "message": {"role": "user", "content": f"content {session_id}"},
    }


def test_replaced_file_is_reimported_as_correct_session(tmp_path):
    root = tmp_path / "pi"
    root.mkdir()
    path = root / "session.jsonl"
    path.write_text(json.dumps(record("first", "f1")) + "\n", encoding="utf-8")
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path=str(root)))
    collector = CollectorService(store)
    assert collector.sync_source(source_id)["inserted"] == 1
    os.unlink(path)
    path.write_text(json.dumps(record("second", "s1")) + "\n", encoding="utf-8")
    assert collector.sync_source(source_id)["inserted"] == 1
    assert store.get_session_by_source_session_id(source_id, "first")
    assert store.get_session_by_source_session_id(source_id, "second")
    store.close()
