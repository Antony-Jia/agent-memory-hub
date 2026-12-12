from services.core.database.store import SQLiteStore
from services.core.mcp.server import MCPReadOnlyServer, create_mcp_server


def test_mcp_server_factory_and_readonly_call(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    server = create_mcp_server(store)
    assert server.name == "agent-memory-hub"
    service = MCPReadOnlyServer(store)
    assert service.call("list_tasks") == []
    try:
        service.call("thread/delete", {})
    except ValueError as exc:
        assert "forbidden" in str(exc)
    else:
        raise AssertionError("mutation-like unknown method must not be exposed")
    store.close()


def test_mcp_session_events_response_budget_sets_explicit_continuation(tmp_path):
    from datetime import datetime, timezone
    from packages.contracts.events import AgentEvent
    from packages.contracts.sessions import AgentSource, SessionInfo

    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="large-events"))
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="large-events",
                sequence_no=index,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="assistant.message",
                actor="assistant",
                payload={"content": f"{index:02d}-" + "x" * 7900},
            )
            for index in range(40)
        ],
    )
    service = MCPReadOnlyServer(store)
    first = service.call("get_session_events", {"session_id": session_id, "limit": 50})
    assert first["response_limited"] is True
    assert len(first["items"]) < 40
    assert first["next_cursor"]
    assert any("256 KiB" in item for item in first["warnings"])
    seen = set()
    cursor = first["next_cursor"]
    current = first
    for _ in range(5):
        ids = {item["id"] for item in current["items"]}
        assert not seen & ids
        seen |= ids
        if not current.get("next_cursor"):
            break
        current = service.call("get_session_events", {"session_id": session_id, "limit": 50, "cursor": current["next_cursor"]})
    assert len(seen) == 40
    store.close()
