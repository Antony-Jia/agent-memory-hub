from datetime import datetime, timezone

import pytest

from packages.contracts.canvases import CanvasEdge, CanvasGraph, CanvasNode, CanvasSaveRequest
from packages.contracts.events import AgentEvent
from packages.contracts.sessions import AgentSource, SessionInfo
from packages.contracts.tasks import Task
from services.core.canvas_engine.engine import CanvasEngine, CanvasError
from services.core.database.store import SQLiteStore
from services.core.memory_engine.engine import MemoryEngine


def seed(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/project", "project")
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s1", project_id=project_id))
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s1",
                sequence_no=0,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="user.message",
                actor="user",
                payload={"content": "断网测试失败，必须保留离线能力"},
            )
        ],
    )
    event = store.materialize_session_events(session_id)[0][0]
    task_id = store.create_task(Task(title="搜索", objective="继续开发", project_id=project_id))
    store.link_task_session(task_id, session_id)
    memory = MemoryEngine(store).create_memory(
        scope="project",
        scope_id=project_id,
        kind="decision",
        subject="search.backend",
        content="搜索仅使用本地索引",
        evidence=[{"session_id": session_id, "event_id": event["id"], "role": "user", "quote": "必须保留离线能力"}],
    )
    memory = MemoryEngine(store).review_memory(memory["id"], action="confirm", expected_revision=1)
    return store, task_id, session_id, event, memory


def graph(memory_id, event_id):
    return CanvasGraph(
        nodes=[
            CanvasNode(id="memory", type="memory", data={"memory_id": memory_id, "revision": 1}, position={"x": 0, "y": 0}),
            CanvasNode(id="failure", type="excerpt", data={"event_ids": [event_id]}, position={"x": 0, "y": 100}),
            CanvasNode(id="dev", type="context", label="开发续接", position={"x": 300, "y": 0}),
            CanvasNode(id="test", type="context", label="测试复现", position={"x": 300, "y": 160}),
        ],
        edges=[
            CanvasEdge(source="memory", target="dev", type="include", pinned=True),
            CanvasEdge(source="failure", target="dev", type="exclude"),
            CanvasEdge(source="memory", target="test", type="include"),
            CanvasEdge(source="failure", target="test", type="include"),
        ],
        viewport={"x": 10, "y": 20, "zoom": 0.8},
    )


def test_canvas_two_outputs_non_destructive_exclusion_and_revision_conflict(tmp_path):
    store, task_id, _session_id, event, memory = seed(tmp_path)
    engine = CanvasEngine(store)
    canvas = engine.create_canvas(task_id, "交接画布", graph(memory["id"], event["id"]))
    dev = engine.preview(canvas["id"], 1, "dev")
    test = engine.preview(canvas["id"], 1, "test")
    assert "搜索仅使用本地索引" in dev["text"]
    assert "断网测试失败" not in dev["text"]
    assert "断网测试失败" in test["text"]
    assert any(item["node_id"] == "failure" and item["reason"] == "excluded for this output" for item in dev["omitted"])
    updated = engine.save_canvas(
        canvas["id"],
        CanvasSaveRequest(base_revision=1, nodes=graph(memory["id"], event["id"]).nodes, edges=graph(memory["id"], event["id"]).edges, viewport={"x": 1}, title="新标题"),
    )
    assert updated["current_revision"] == 2
    with pytest.raises(CanvasError) as exc:
        engine.save_canvas(canvas["id"], CanvasSaveRequest(base_revision=1, nodes=[], edges=[], viewport={}))
    assert exc.value.code == "REVISION_CONFLICT"
    original = engine.get_canvas(canvas["id"], revision=1)
    assert original["graph"]["viewport"]["x"] == 10
    store.close()


def test_canvas_rejects_cycles_and_stale_memory_is_not_effective(tmp_path):
    store, task_id, _session_id, event, memory = seed(tmp_path)
    engine = CanvasEngine(store)
    cyclic = CanvasGraph(
        nodes=[CanvasNode(id="a", type="context"), CanvasNode(id="b", type="context")],
        edges=[CanvasEdge(source="a", target="b"), CanvasEdge(source="b", target="a")],
    )
    with pytest.raises(CanvasError):
        engine.create_canvas(task_id, "循环", cyclic)
    MemoryEngine(store).review_memory(memory["id"], action="archive", expected_revision=1)
    canvas = engine.create_canvas(task_id, "失效", graph(memory["id"], event["id"]))
    preview = engine.preview(canvas["id"], 1, "test")
    assert "搜索仅使用本地索引" not in preview["text"]
    assert any(item.get("memory_id") == memory["id"] for item in preview["invalid"])
    store.close()


def test_exclusion_dominates_duplicate_upstream_paths_and_dangling_nodes_are_rejected(tmp_path):
    store, task_id, _session_id, event, memory = seed(tmp_path)
    engine = CanvasEngine(store)
    graph = CanvasGraph(
        nodes=[
            CanvasNode(id="shared", type="excerpt", data={"event_ids": [event["id"]]}),
            CanvasNode(id="middle", type="context", label="中间输出"),
            CanvasNode(id="dev", type="context", label="开发"),
        ],
        edges=[
            CanvasEdge(source="shared", target="middle", type="include"),
            CanvasEdge(source="middle", target="dev", type="exclude"),
            CanvasEdge(source="shared", target="dev", type="include"),
        ],
    )
    canvas = engine.create_canvas(task_id, "排除优先", graph)
    preview = engine.preview(canvas["id"], 1, "dev")
    assert "断网测试失败" not in preview["text"]
    assert any(item.get("node_id") == "shared" and item.get("reason") == "excluded for this output" for item in preview["omitted"])

    dangling = CanvasGraph(
        nodes=[CanvasNode(id="loose", type="note", data={"text": "未连接"}), CanvasNode(id="out", type="context")],
        edges=[],
    )
    with pytest.raises(CanvasError) as exc:
        engine.create_canvas(task_id, "悬空", dangling)
    assert "dangling" in str(exc.value)
    store.close()


def test_expired_memory_is_paused_in_canvas_preview(tmp_path):
    store, task_id, _session_id, event, memory = seed(tmp_path)
    engine = CanvasEngine(store)
    memory_engine = MemoryEngine(store)
    memory_engine.patch_memory(memory["id"], {"expires_at": "2020-01-01T00:00:00+00:00"})
    canvas = engine.create_canvas(task_id, "过期", graph(memory["id"], event["id"]))
    preview = engine.preview(canvas["id"], 1, "test")
    assert "搜索仅使用本地索引" not in preview["text"]
    assert any(item.get("memory_id") == memory["id"] for item in preview["invalid"])
    store.close()
