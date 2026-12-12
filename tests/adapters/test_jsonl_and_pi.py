import json
from pathlib import Path

from adapters.base.jsonl import read_jsonl_increment
from adapters.pi.parser import PiParser


def test_incremental_jsonl_keeps_partial_line(tmp_path):
    path = tmp_path / "events.jsonl"
    first = {"id": "1", "type": "message"}
    path.write_text(json.dumps(first) + "\n" + '{"id":"2"', encoding="utf-8")
    result = read_jsonl_increment(path)
    assert result.records == [first]
    assert result.offset == len(json.dumps(first) + "\n")
    with path.open("a", encoding="utf-8") as handle:
        handle.write(',"type":"message"}\n')
    second = read_jsonl_increment(path, result.offset)
    assert second.records == [{"id": "2", "type": "message"}]


def test_pi_parser_messages_tools_usage_and_branch():
    path = Path("tests/fixtures/pi/session001.jsonl")
    parser = PiParser()
    result = parser.read_file(path)
    session_id, events = parser.normalize_file(result.records, path=path)
    assert session_id == "s1"
    types = [event.type for event in events]
    assert "session.start" in types
    assert "user.message" in types
    assert "assistant.message" in types
    assert "command.exec" in types
    assert "tool.result" in types
    assert "usage.recorded" in types
    assert "context.compact" in types
    user = next(event for event in events if event.type == "user.message")
    assert user.parent_event_id == "s1"
    tool = next(event for event in events if event.type == "command.exec")
    assert tool.tool_name == "run_command"
    assert tool.parent_event_id == "e2"
    usage = next(event for event in events if event.type == "usage.recorded")
    assert usage.usage["total_tokens"] == 15
