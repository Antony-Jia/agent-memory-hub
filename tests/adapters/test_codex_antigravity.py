import json
from pathlib import Path

from adapters.antigravity.adapter import AntigravityAdapter
from adapters.antigravity.hook_installer import merge_hooks
from adapters.antigravity.parser import AntigravityTranscriptParser
from adapters.codex.parser import CodexRolloutParser


def test_codex_rollout_parser():
    path = Path("tests/fixtures/codex/rollout-test.jsonl")
    parser = CodexRolloutParser()
    result = parser.read_file(path)
    session_id, events = parser.normalize_file(result.records, path=path)
    assert session_id == "thread-1"
    types = [event.type for event in events]
    assert "session.start" in types
    assert "user.message" in types
    assert "assistant.message" in types
    assert "tool.call" in types
    assert "usage.recorded" in types
    assert next(event for event in events if event.type == "tool.call").tool_name == "shell"


def test_codex_parser_tool_results_files_and_subagents():
    parser = CodexRolloutParser()
    cases = [
        ({"type": "response_item", "payload": {"item": {"type": "function_call_output", "call_id": "c1", "output": "ok"}}}, "tool.result"),
        ({"type": "event_msg", "payload": {"type": "patch_apply_begin", "path": "a.py"}}, "file.write"),
        ({"type": "event_msg", "payload": {"type": "mcp_tool_call_end", "name": "github"}}, "tool.result"),
        ({"type": "event_msg", "payload": {"type": "subagent_started", "name": "reviewer"}}, "tool.call"),
        ({"type": "event_msg", "payload": {"type": "turn_failed"}}, "task.failed"),
    ]
    for sequence, (record, expected) in enumerate(cases):
        events = parser.normalize(record, source_session_id="thread", sequence=sequence, source_ref="test")
        assert events[0].type == expected


def test_antigravity_transcript_parser():
    path = Path("tests/fixtures/antigravity/transcript.jsonl")
    parser = AntigravityTranscriptParser()
    result = parser.read_file(path)
    session_id, events = parser.normalize_file(result.records, path=path)
    assert session_id == "conv-1"
    assert [event.type for event in events] == ["session.start", "tool.call", "tool.result", "usage.recorded"]
    assert events[1].tool_name == "run_command"
    assert events[2].tool_name == "run_command"
    assert events[3].usage["total_tokens"] == 10


def test_antigravity_hook_merge_preserves_existing():
    existing = {
        "other-tool": {"SessionStart": [{"type": "command", "command": "other"}]},
        "amh-collector": {"SessionStart": [{"type": "command", "command": "old"}]},
    }
    merged = merge_hooks(existing, "/usr/local/bin/amh-hook")
    assert merged["other-tool"] == existing["other-tool"]
    assert {"type": "command", "command": "old"} in merged["amh-collector"]["SessionStart"]
    assert any("/usr/local/bin/amh-hook session-start" in json.dumps(item) for item in merged["amh-collector"]["SessionStart"])


def test_antigravity_adapter_prefers_full_transcripts_and_ignores_chunks(tmp_path):
    logs = tmp_path / "brain" / "conversation-1" / ".system_generated" / "logs"
    chunks = logs / "chunks" / "transcript_full"
    chunks.mkdir(parents=True)
    (chunks / "00000000.jsonl").write_text("{}\n", encoding="utf-8")
    (logs / "transcript.jsonl").write_text("{}\n", encoding="utf-8")
    (logs / "transcript_full.jsonl").write_text("{}\n", encoding="utf-8")
    files = AntigravityAdapter().iter_session_files(tmp_path)
    assert files == [logs / "transcript_full.jsonl"]


def test_antigravity_real_transcript_shapes_normalize_usage_tools_and_session_id():
    parser = AntigravityTranscriptParser()
    path = Path("/home/user/.gemini/antigravity/brain/conversation-1/.system_generated/logs/transcript_full.jsonl")
    records = [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "created_at": "2026-01-01T00:00:00Z", "content": "hello"},
        {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-01-01T00:00:01Z",
            "model": "gemini-test",
            "input_tokens": 10,
            "cache_read_tokens": 2,
            "output_tokens": 3,
            "thinking": "private chain",
            "tool_calls": [{"name": "read_file", "args": {"path": "a.py"}}],
        },
        {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE", "created_at": "2026-01-01T00:00:02Z", "content": "file contents"},
    ]
    session_id, events = parser.normalize_file(records, path=path)
    assert session_id == "conversation-1"
    types = [event.type for event in events]
    assert types == ["user.message", "usage.recorded", "tool.call", "tool.result"]
    usage = events[1].usage
    assert usage["input_tokens"] == 10
    assert usage["cached_tokens"] == 2
    assert events[2].tool_name == "read_file"
    assert events[3].payload["extracted_text"] == "file contents"
    assert not any("private chain" in (event.payload.get("extracted_text") or "") for event in events)


def test_codex_real_pascal_case_shapes_and_reasoning_hidden():
    parser = CodexRolloutParser()
    command = parser.normalize(
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "CommandExecution", "id": "cmd1", "command": "ls", "aggregated_output": "ok"}}},
        source_session_id="thread",
        sequence=1,
        source_ref="test",
    )
    assert command[0].type == "command.exec"
    assert command[0].tool_name == "shell"
    assert command[0].payload["extracted_text"] == "ls\nok"

    user = parser.normalize(
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "id": "u1", "content": "hello"}}},
        source_session_id="thread",
        sequence=2,
        source_ref="test",
    )
    assert user[0].type == "user.message"

    reasoning = parser.normalize(
        {"type": "response_item", "payload": {"type": "reasoning", "summary": "private", "encrypted_content": "secret"}},
        source_session_id="thread",
        sequence=3,
        source_ref="test",
    )
    assert reasoning[0].type == "session.update"
    assert reasoning[0].payload["type"] == "reasoning"

    mcp = parser.normalize(
        {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "McpToolCall", "id": "m1", "tool": "search", "arguments": "{}", "result": "done"}}},
        source_session_id="thread",
        sequence=4,
        source_ref="test",
    )
    assert [event.type for event in mcp] == ["mcp.call", "tool.result"]

    token_count = parser.normalize(
        {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 1}}}},
        source_session_id="thread",
        sequence=5,
        source_ref="test",
    )
    assert token_count[0].type == "session.update"

    usage = parser.normalize(
        {"type": "token_usage_record", "payload": {"usage": {"input_tokens": 2, "cached_input_tokens": 1, "reasoning_output_tokens": 1}}},
        source_session_id="thread",
        sequence=6,
        source_ref="test",
    )
    assert usage[0].type == "usage.recorded"
    assert usage[0].usage["cached_tokens"] == 1
    assert usage[0].usage["reasoning_tokens"] == 1
