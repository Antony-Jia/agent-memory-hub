import json

from adapters.codex.app_server import export_app_server_snapshot
from adapters.codex.parser import CodexRolloutParser


class FakeClient:
    def start(self):
        pass

    def stop(self):
        pass

    def list_loaded_threads(self):
        return {"threads": [{"threadId": "thread-1"}]}

    def iter_threads(self, limit=100):
        yield {"threadId": "thread-1", "title": "Snapshot"}

    def read_thread(self, thread_id):
        return {"threadId": thread_id, "cwd": "/tmp/project"}

    def get_thread_goal(self, thread_id):
        return {"goal": "finish tests"}

    def iter_turns(self, thread_id, limit=100):
        yield {"id": "turn-1", "type": "user_message", "role": "user", "content": "实现测试", "timestamp": "2026-12-09T10:00:00Z"}

    def iter_items(self, thread_id, limit=100):
        yield {"id": "item-1", "type": "assistant_message", "role": "assistant", "content": "完成", "timestamp": "2026-12-09T10:00:01Z"}


def test_app_server_snapshot_exports_and_parses(tmp_path):
    result = export_app_server_snapshot(tmp_path, client_factory=FakeClient)
    assert result["threads"] == 1
    snapshot = next(tmp_path.glob("*.jsonl"))
    records = [json.loads(line) for line in snapshot.read_text().splitlines()]
    session_id, events = CodexRolloutParser().normalize_file(records, path=snapshot)
    assert session_id == "thread-1"
    event_types = {event.type for event in events}
    assert "session.start" in event_types
    assert "user.message" in event_types
    assert "assistant.message" in event_types


def test_app_server_nested_item_shape_parses():
    parser = CodexRolloutParser()
    events = parser.normalize(
        {
            "type": "response_item",
            "payload": {
                "item": {
                    "turnId": "turn-1",
                    "item": {
                        "type": "userMessage",
                        "id": "item-1",
                        "content": [{"type": "text", "text": "hello"}],
                        "startedAtMs": 1796864036637,
                    },
                }
            },
        },
        source_session_id="thread-1",
        sequence=1,
        source_ref="snapshot",
    )
    assert events[0].type == "user.message"
    assert events[0].payload["extracted_text"] == "hello"
