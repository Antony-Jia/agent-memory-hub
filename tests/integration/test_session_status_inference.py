import json

from packages.contracts.sessions import AgentSource
from services.core.collector.service import CollectorService
from services.core.database.store import SQLiteStore


def test_failed_turn_marks_session_failed_and_status_survives_resync(tmp_path):
    root = tmp_path / "codex"
    root.mkdir()
    path = root / "rollout.jsonl"
    records = [
        {"type": "session_meta", "payload": {"session_meta": {"thread_id": "t1"}}},
        {"type": "event_msg", "payload": {"type": "turn_failed", "error": "boom"}},
    ]
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="codex", display_name="Codex", root_path=str(root)))
    collector = CollectorService(store)
    collector.sync_source(source_id)
    session = store.get_session_by_source_session_id(source_id, "t1")
    assert session["status"] == "failed"
    collector.sync_source(source_id)
    session = store.get_session_by_source_session_id(source_id, "t1")
    assert session["status"] == "failed"
    store.close()
