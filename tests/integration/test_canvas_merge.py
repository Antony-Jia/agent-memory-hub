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
    # The excluded event is the only evidence supporting the pinned decision.
    assert "搜索仅使用本地索引" not in dev["text"]
    assert dev["pinned_conflicts"] == ["memory"]
    from packages.contracts.contexts import ContextPreviewRequest
    from services.core.context_engine.preview import ContextError, ContextPreviewService

    with pytest.raises(ContextError) as caught:
        ContextPreviewService(store).preview(ContextPreviewRequest(
            task_id=task_id, canvas_id=canvas["id"], canvas_revision=1, output_node_id="dev", budget_tokens=8000,
        ))
    assert caught.value.code == "UNRESOLVED_CONFLICT"
    assert "搜索仅使用本地索引" in test["text"]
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
    saved_dangling = engine.create_canvas(task_id, "悬空", dangling)
    assert any("dangling" in w for w in saved_dangling["validation"]["warnings"])
    dangling_preview = engine.preview(saved_dangling["id"], 1, "out")
    assert "未连接" not in dangling_preview["text"]
    store.close()


def test_session_events_merge_into_bounded_range_items(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/project", "project")
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s-merge", project_id=project_id))
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s-merge",
                sequence_no=index,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="assistant.message",
                actor="assistant",
                payload={"content": f"第{index}条进展记录" + "细节" * 10},
            )
            for index in range(6)
        ],
    )
    task_id = store.create_task(Task(title="合并", objective="验证事件区间合并", project_id=project_id))
    store.link_task_session(task_id, session_id)
    engine = CanvasEngine(store)
    canvas = engine.create_canvas(
        task_id,
        "画布",
        CanvasGraph(
            nodes=[
                CanvasNode(id="sess", type="session", data={"session_id": session_id}),
                CanvasNode(id="out", type="context", label="输出"),
            ],
            edges=[CanvasEdge(source="sess", target="out", type="include")],
        ),
    )
    preview = engine.preview(canvas["id"], 1, "out")
    excerpt_items = [item for item in preview["items"] if item["kind"] == "excerpt"]
    assert len(excerpt_items) == 1
    assert excerpt_items[0]["event_count"] == 6
    assert len(excerpt_items[0]["event_ids"]) == 6
    assert len(preview["evidence"]) == 6
    for index in range(6):
        assert f"第{index}条进展记录" in preview["text"]
    store.close()


def test_long_event_ranges_split_into_multiple_cards(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/project", "project")
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s-long", project_id=project_id))
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s-long",
                sequence_no=index,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="assistant.message",
                actor="assistant",
                payload={"content": f"长记录{index}" + "细节" * 400},
            )
            for index in range(6)
        ],
    )
    task_id = store.create_task(Task(title="拆分", objective="验证长区间拆分", project_id=project_id))
    store.link_task_session(task_id, session_id)
    engine = CanvasEngine(store)
    canvas = engine.create_canvas(
        task_id,
        "画布",
        CanvasGraph(
            nodes=[
                CanvasNode(id="sess", type="session", data={"session_id": session_id}),
                CanvasNode(id="out", type="context", label="输出"),
            ],
            edges=[CanvasEdge(source="sess", target="out", type="include")],
        ),
    )
    preview = engine.preview(canvas["id"], 1, "out")
    excerpt_items = [item for item in preview["items"] if item["kind"] == "excerpt"]
    assert len(excerpt_items) > 1
    assert sum(item["event_count"] for item in excerpt_items) == 6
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


def test_artifact_evidence_ref_matches_its_own_entry(tmp_path):
    store, task_id, session_id, _event, _memory = seed(tmp_path)
    artifact_id = store.ensure_artifact(session_id=session_id, task_id=task_id, path="/tmp/out.txt")
    engine = CanvasEngine(store)
    canvas = engine.create_canvas(
        task_id,
        "证据引用",
        CanvasGraph(
            nodes=[
                CanvasNode(id="art", type="artifact", data={"artifact_id": artifact_id}),
                CanvasNode(id="note", type="note", data={"text": "备注内容"}),
                CanvasNode(id="out", type="context", label="输出"),
            ],
            edges=[
                CanvasEdge(source="art", target="out", type="include"),
                CanvasEdge(source="note", target="out", type="include"),
            ],
        ),
    )
    preview = engine.preview(canvas["id"], 1, "out")
    refs = [entry["ref"] for entry in preview["evidence"]]
    assert len(refs) == len(set(refs))
    evidence_by_item = {entry["item_id"]: entry for entry in preview["evidence"]}
    artifact_item = next(item for item in preview["items"] if item["kind"] == "artifact")
    note_item = next(item for item in preview["items"] if item["kind"] == "note")
    artifact_entry = evidence_by_item[artifact_item["item_id"]]
    assert artifact_item["evidence_refs"] == [artifact_entry["ref"]]
    assert artifact_item["evidence_refs"][0] != note_item["evidence_refs"][0]
    store.close()


def seed_two_events(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/project", "project")
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s-span", project_id=project_id))
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s-span",
                sequence_no=index,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="user.message",
                actor="user",
                payload={"content": text},
            )
            for index, text in enumerate(["必须保留离线能力", "继续本地搜索开发"])
        ],
    )
    events = store.materialize_session_events(session_id)[0]
    task_id = store.create_task(Task(title="排除", objective="验证事件区间排除", project_id=project_id))
    store.link_task_session(task_id, session_id)
    return store, task_id, session_id, events


def test_canvas_session_include_with_excerpt_exclude_omits_excluded_event(tmp_path):
    store, task_id, _session_id, events = seed_two_events(tmp_path)
    engine = CanvasEngine(store)
    canvas = engine.create_canvas(
        task_id,
        "跨节点排除",
        CanvasGraph(
            nodes=[
                CanvasNode(id="sess", type="session", data={"session_id": _session_id}),
                CanvasNode(id="ex", type="excerpt", data={"event_ids": [events[0]["id"]]}),
                CanvasNode(id="out", type="context", label="输出"),
            ],
            edges=[
                CanvasEdge(source="sess", target="out", type="include"),
                CanvasEdge(source="ex", target="out", type="exclude"),
            ],
        ),
    )
    preview = engine.preview(canvas["id"], 1, "out")
    assert "必须保留离线能力" not in preview["text"]
    assert "继续本地搜索开发" in preview["text"]
    assert all(events[0]["id"] != item.get("event_id") and events[0]["id"] not in (item.get("event_ids") or []) for item in preview["items"])
    assert all(entry.get("event_id") != events[0]["id"] for entry in preview["evidence"])
    assert any(item.get("event_id") == events[0]["id"] and "excluded" in str(item.get("reason")) for item in preview["omitted"])
    store.close()


def test_canvas_partial_event_range_exclusion_and_pin_conflict(tmp_path):
    store, task_id, session_id, _events = seed_two_events(tmp_path)
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s-span",
                sequence_no=2,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="user.message",
                actor="user",
                payload={"content": "AAA必须保留离线能力BBB"},
            )
        ],
    )
    event = store.materialize_session_events(session_id)[0][-1]
    start = "AAA必须保留离线能力BBB".index("必须")
    end = start + len("必须保留离线能力")
    engine = CanvasEngine(store)
    canvas = engine.create_canvas(
        task_id,
        "区间排除",
        CanvasGraph(
            nodes=[
                CanvasNode(id="sess", type="session", data={"session_id": session_id, "event_ids": [event["id"]]}),
                CanvasNode(
                    id="ex",
                    type="excerpt",
                    data={"event_ids": [event["id"]], "ranges": {event["id"]: {"start": start, "end": end}}},
                ),
                CanvasNode(id="out", type="context", label="输出"),
            ],
            edges=[
                CanvasEdge(source="sess", target="out", type="include", pinned=True),
                CanvasEdge(source="ex", target="out", type="exclude"),
            ],
        ),
    )
    preview = engine.preview(canvas["id"], 1, "out")
    assert "必须保留离线能力" not in preview["text"]
    assert "AAA" in preview["text"] and "BBB" in preview["text"]
    assert all("必须保留离线能力" not in str(entry.get("quote") or "") for entry in preview["evidence"])
    assert any("pinned input conflicts" in warning for warning in preview["warnings"])
    assert any(item.get("event_id") == event["id"] and item.get("reason") == "excluded by event range" for item in preview["omitted"])
    store.close()


def test_canvas_cross_node_memory_and_artifact_exclusion(tmp_path):
    store, task_id, session_id, events = seed_two_events(tmp_path)
    memory = MemoryEngine(store).create_memory(
        scope="task",
        scope_id=task_id,
        kind="constraint",
        subject="离线",
        content="必须保留离线能力",
        evidence=[{"session_id": session_id, "event_id": events[0]["id"], "role": "user", "quote": "必须保留离线能力"}],
    )
    memory = MemoryEngine(store).review_memory(memory["id"], action="confirm", expected_revision=1)
    artifact_id = store.ensure_artifact(session_id=session_id, task_id=task_id, path="/tmp/out.txt")
    engine = CanvasEngine(store)
    canvas = engine.create_canvas(
        task_id,
        "跨节点记忆排除",
        CanvasGraph(
            nodes=[
                CanvasNode(id="mem_in", type="memory", data={"memory_id": memory["id"], "revision": 1}),
                CanvasNode(id="mem_ex", type="memory", data={"memory_id": memory["id"], "revision": 1}),
                CanvasNode(id="art_in", type="artifact", data={"artifact_id": artifact_id}),
                CanvasNode(id="art_ex", type="artifact", data={"artifact_id": artifact_id}),
                CanvasNode(id="note", type="note", data={"text": "保留备注"}),
                CanvasNode(id="out", type="context", label="输出"),
            ],
            edges=[
                CanvasEdge(source="mem_in", target="out", type="include"),
                CanvasEdge(source="mem_ex", target="out", type="exclude"),
                CanvasEdge(source="art_in", target="out", type="include"),
                CanvasEdge(source="art_ex", target="out", type="exclude"),
                CanvasEdge(source="note", target="out", type="include"),
            ],
        ),
    )
    preview = engine.preview(canvas["id"], 1, "out")
    assert "必须保留离线能力" not in preview["text"]
    assert "保留备注" in preview["text"]
    assert "/tmp/out.txt" not in preview["text"]
    assert all(item.get("memory_id") != memory["id"] for item in preview["items"])
    assert all(item.get("artifact_id") != artifact_id for item in preview["items"])
    assert all(entry.get("memory_id") != memory["id"] and entry.get("artifact_id") != artifact_id for entry in preview["evidence"])
    assert any(item.get("memory_id") == memory["id"] and "excluded" in str(item.get("reason")) for item in preview["omitted"])
    assert any(item.get("artifact_id") == artifact_id and "excluded" in str(item.get("reason")) for item in preview["omitted"])
    store.close()


def test_excerpt_unicode_code_point_range_with_emoji(tmp_path):
    import hashlib

    store, task_id, session_id, _event, _memory = seed(tmp_path)
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s1",
                sequence_no=99,
                timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
                type="assistant.message",
                actor="assistant",
                payload={"content": "甲😀乙丙丁"},
            )
        ],
    )
    event_id = store.materialize_session_events(session_id)[0][-1]["id"]
    expected_slice = "甲😀乙丙丁"[1:4]
    assert expected_slice == "😀乙丙"
    digest = hashlib.sha256(expected_slice.encode("utf-8")).hexdigest()
    engine = CanvasEngine(store)
    canvas = engine.create_canvas(
        task_id,
        "画布",
        CanvasGraph(
            nodes=[
                CanvasNode(
                    id="exc",
                    type="excerpt",
                    data={"event_ids": [event_id], "ranges": {event_id: {"start": 1, "end": 4, "hash": digest}}},
                ),
                CanvasNode(id="out", type="context", label="输出"),
            ],
            edges=[CanvasEdge(source="exc", target="out", type="include")],
        ),
    )
    preview = engine.preview(canvas["id"], 1, "out")
    assert not [item for item in preview["invalid"] if item.get("reason") == "SOURCE_CHANGED"]
    assert expected_slice in preview["text"]
    store.close()


@pytest.mark.parametrize("reverse", [True, False])
def test_pin_survives_overlapping_session_and_excerpt(tmp_path, reverse):
    store, task, session, event, _ = seed(tmp_path)
    engine = CanvasEngine(store)
    edges = [CanvasEdge(source="s", target="o", type="include"),
             CanvasEdge(source="x", target="o", type="include", pinned=True)]
    canvas = engine.create_canvas(task, "固定选段", CanvasGraph(nodes=[
        CanvasNode(id="s", type="session", data={"session_id": session}),
        CanvasNode(id="x", type="excerpt", data={"event_ids": [event["id"]], "start_offset": 7}),
        CanvasNode(id="o", type="context"),
    ], edges=edges[::-1] if reverse else edges))
    items = engine.preview(canvas["id"], 1, "o")["items"]
    assert [i["text"] for i in items if i["pinned"]] == [event["content_text"][7:]]
    assert [i["text"] for i in items if not i["pinned"]] == [event["content_text"][:7]]
    store.close()


def test_session_snapshot_survives_autosave_while_live_follows_new_events(tmp_path):
    store, task, session, event, _ = seed(tmp_path)
    engine = CanvasEngine(store)
    source = CanvasGraph(nodes=[
        CanvasNode(id="fixed", type="session", data={"session_id": session}),
        CanvasNode(id="live", type="session", data={"session_id": session, "mode": "live"}),
        CanvasNode(id="a", type="context"),
        CanvasNode(id="b", type="context"),
    ], edges=[
        CanvasEdge(source="fixed", target="a", type="include"),
        CanvasEdge(source="live", target="b", type="include"),
    ])
    canvas = engine.create_canvas(task, "会话范围", source)
    assert canvas["graph"]["nodes"][0]["data"]["event_ids"] == [event["id"]]
    store.insert_events(session, [AgentEvent(
        source="pi", source_session_id="s1", sequence_no=1, timestamp=datetime.now(timezone.utc),
        type="user.message", actor="user", payload={"content": "后来追加的消息"},
    )])
    engine.save_canvas(canvas["id"], CanvasSaveRequest(base_revision=1, nodes=source.nodes, edges=source.edges))
    for revision in (1, 2):
        fixed = engine.preview(canvas["id"], revision, "a")
        assert "断网测试失败" in fixed["text"]
        assert "后来追加的消息" not in fixed["text"]
        assert "后来追加的消息" in engine.preview(canvas["id"], revision, "b")["text"]
    store.close()
