import json

from packages.contracts.sessions import AgentSource
from packages.contracts.tasks import Task
from services.core.collector.service import CollectorService
from services.core.database.store import SQLiteStore


def test_explicit_task_id_links_session_automatically(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    task_id = store.create_task(Task(title="目标任务"))
    root = tmp_path / "pi"
    root.mkdir()
    record = {
        "id": "e1",
        "type": "message",
        "timestamp": "2026-12-09T10:00:00Z",
        "message": {"role": "user", "content": f"继续实现 amh-task:{task_id}"},
    }
    (root / "session.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path=str(root)))
    assert CollectorService(store).sync_source(source_id)["inserted"] == 1
    sessions = store.task_sessions(task_id)
    assert len(sessions) == 1
    store.close()
