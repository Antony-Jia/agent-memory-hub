import json

from packages.contracts.sessions import AgentSource
from services.core.collector.service import CollectorService
from services.core.database.store import SQLiteStore


def message(session_id, event_id, extra=None):
    record = {
        "id": event_id,
        "session_id": session_id,
        "type": "message",
        "timestamp": "2026-12-09T10:00:00Z",
        "message": {"role": "user", "content": "测试"},
    }
    record.update(extra or {})
    return record


def test_forked_session_preserves_parent_link(tmp_path):
    root = tmp_path / "pi"
    root.mkdir()
    (root / "a-parent.jsonl").write_text(json.dumps(message("parent", "p1")) + "\n", encoding="utf-8")
    (root / "0-child.jsonl").write_text(
        json.dumps(message("child", "c1", {"parentSessionId": "parent"})) + "\n",
        encoding="utf-8",
    )
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path=str(root)))
    CollectorService(store).sync_source(source_id)
    parent = store.get_session_by_source_session_id(source_id, "parent")
    child = store.get_session_by_source_session_id(source_id, "child")
    assert child["parent_session_id"] == parent["id"]
    store.close()
