from datetime import datetime, timezone

from packages.contracts.events import AgentEvent
from packages.contracts.sessions import AgentSource, SessionInfo
from services.core.database.store import SQLiteStore


def make_store(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s1", title="test"))
    return store, source_id, session_id


def make_event(payload=None):
    return AgentEvent(
        source="pi",
        source_session_id="s1",
        timestamp=datetime(2026, 12, 9, tzinfo=timezone.utc),
        type="user.message",
        actor="user",
        payload=payload or {"message": {"content": "hello database"}},
        usage={"input_tokens": 1, "output_tokens": 2},
    )


def test_event_dedupe_search_usage_and_sanitizer(tmp_path):
    store, _, session_id = make_store(tmp_path)
    event = make_event({"message": {"content": "hello database"}, "api_key": "secret-value"})
    first = store.insert_events(session_id, [event])
    second = store.insert_events(session_id, [make_event({"message": {"content": "hello database"}, "api_key": "secret-value"})])
    assert first["inserted"] == 1
    assert second["inserted"] == 0
    assert second["duplicates"] == 1
    results = store.search_events("database")
    assert len(results) == 1
    assert "secret-value" not in results[0]["content_text"]
    assert results[0]["payload"]["api_key"] == "[REDACTED]"
    usage = store.usage_summary()
    assert usage["totals"]["total_tokens"] == 3
    store.close()


def test_dedupe_prefers_stable_source_event_id(tmp_path):
    store, _, session_id = make_store(tmp_path)
    first_event = make_event()
    first_event.source_event_id = "stable-1"
    second_event = make_event()
    second_event.source_event_id = "stable-1"
    second_event.timestamp = datetime(2026, 12, 10, tzinfo=timezone.utc)
    assert store.insert_events(session_id, [first_event])["inserted"] == 1
    assert store.insert_events(session_id, [second_event])["duplicates"] == 1
    store.close()


def test_same_source_event_id_can_exist_in_distinct_sessions(tmp_path):
    store, source_id, first_session = make_store(tmp_path)
    second_session = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s2"))
    first = make_event()
    first.source_event_id = "shared-original-id"
    second = make_event()
    second.source_session_id = "s2"
    second.source_event_id = "shared-original-id"
    assert store.insert_events(first_session, [first])["inserted"] == 1
    assert store.insert_events(second_session, [second])["inserted"] == 1
    store.close()


def test_artifact_inference_from_tool_result(tmp_path):
    store, _, session_id = make_store(tmp_path)
    event = make_event()
    event.type = "tool.result"
    event.actor = "tool"
    event.tool_name = "write_file"
    event.payload = {"output": "wrote /tmp/example.py"}
    assert store.insert_events(session_id, [event])["inserted"] == 1
    artifacts = store.list_artifacts(session_id)
    assert artifacts[0]["operation"] == "file.write"
    assert artifacts[0]["path"].endswith("example.py")
    store.close()


def test_artifact_extraction_does_not_confuse_cwd_with_target_file(tmp_path):
    store, _, session_id = make_store(tmp_path)
    event = make_event()
    event.type = "tool.result"
    event.actor = "tool"
    event.tool_name = "write_file"
    event.payload = {"cwd": "/workspace/project", "output": "wrote src/app.py"}
    assert store.insert_events(session_id, [event])["inserted"] == 1
    artifacts = store.list_artifacts(session_id)
    assert artifacts[0]["path"] == "src/app.py"
    store.close()


def test_usage_normalizes_camel_case_and_nested_shapes(tmp_path):
    store, _, session_id = make_store(tmp_path)
    event = make_event()
    event.usage = {"totalTokenUsage": {"inputTokens": "4", "outputTokens": 5, "cachedTokens": 3, "reasoningTokens": 2}, "estimatedCost": "0.25"}
    assert store.insert_events(session_id, [event])["inserted"] == 1
    usage = store.session_usage(session_id)
    assert usage["input_tokens"] == 4
    assert usage["output_tokens"] == 5
    assert usage["total_tokens"] == 9
    assert usage["estimated_cost"] == 0.25
    store.close()


def test_source_disabled_state_survives_rediscovery(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source = AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi")
    source_id = store.upsert_source(source)
    store.set_source_enabled(source_id, False)
    store.upsert_source(source)
    assert store.get_source(source_id)["enabled"] == 0
    store.close()


def test_sync_cursor_roundtrip(tmp_path):
    store, source_id, _ = make_store(tmp_path)
    store.save_sync_cursor(source_id, "/tmp/a.jsonl", 42, file_size=100, file_identity="1:2")
    cursor = store.get_sync_cursor(source_id, "/tmp/a.jsonl")
    assert cursor["byte_offset"] == 42
    assert cursor["file_size"] == 100
    store.close()


def test_same_provider_session_is_unified_across_surfaces(tmp_path):
    from packages.contracts.sessions import AgentSource, SessionInfo

    store = SQLiteStore(tmp_path / "amh.db")
    rollout_source = store.upsert_source(AgentSource(provider="codex", surface="rollout", display_name="Codex", root_path="/tmp/a"))
    app_source = store.upsert_source(AgentSource(provider="codex", surface="app-server", display_name="Codex App", root_path="/tmp/b"))
    first = store.upsert_session(SessionInfo(source_id=rollout_source, source_session_id="thread-1", source_path="/tmp/a/one.jsonl"))
    second = store.upsert_session(SessionInfo(source_id=app_source, source_session_id="thread-1", source_path="/tmp/b/app.jsonl"))
    assert first == second
    session = store.get_session(first)
    assert session["source_path"] == "/tmp/a/one.jsonl"
    assert "/tmp/b/app.jsonl" in session["source_metadata"]["additional_source_paths"]
    store.close()
