import io
import json

from adapters.antigravity.hook_receiver import main, write_spool


def test_hook_spool_write_is_lightweight(tmp_path):
    event = {"hookEventName": "PostToolUse", "toolCall": {"id": "1", "name": "run_command"}}
    path = write_spool(event, tmp_path)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert rows[0]["event"] == event
    assert "received_at" in rows[0]
