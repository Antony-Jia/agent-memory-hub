from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from packages.contracts.canvases import (
    CanvasAssociationRequest,
    CanvasCreateTaskInput,
    CanvasEdge,
    CanvasGraph,
    CanvasNode,
    CanvasSaveRequest,
)
from packages.contracts.contexts import ContextPreviewRequest
from packages.contracts.events import AgentEvent
from packages.contracts.memories import MemoryRunRequest
from packages.contracts.sessions import AgentSource, SessionInfo
from packages.contracts.tags import TagReviewRequest, TagSuggestRequest
from packages.contracts.tasks import Task
from services.core.api.main import create_app
from services.core.canvas_engine.engine import CanvasEngine, CanvasError
from services.core.context_engine.preview import ContextError, ContextPreviewService
from services.core.context_engine.segmentation import pair_attempts, segment_events
from services.core.database.schema import SCHEMA_VERSION
from services.core.database.store import SQLiteStore
from services.core.mcp.server import MCPReadOnlyServer
from services.core.memory_engine.engine import MemoryEngine, MemorySelectionError
from services.core.tag_engine.service import TagService


def _seed_projects(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    src = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    p1 = store.upsert_project("/tmp/proj1", "proj1")
    p2 = store.upsert_project("/tmp/proj2", "proj2")
    s1 = store.upsert_session(SessionInfo(source_id=src, source_session_id="s1", title="S1", project_id=p1))
    s2 = store.upsert_session(SessionInfo(source_id=src, source_session_id="s2", title="S2", project_id=p2))
    s_unattr = store.upsert_session(SessionInfo(source_id=src, source_session_id="s-unattr", title="Unattr", project_id=None))
    return store, src, p1, p2, s1, s2, s_unattr


class FakeLLM:
    def __init__(self, responses):
        self.config = type("Config", (), {"model": "fake-model"})()
        self._responses = list(responses)
        self.calls = []

    def complete_json(self, **kwargs):
        self.calls.append(kwargs)
        if not self._responses:
            return {}
        resp = self._responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


# ---------------------------------------------------------------------------
# Stage 1: Standalone Canvas & Association
# ---------------------------------------------------------------------------

def test_stage1_standalone_canvas_cold_start_snapshot_and_restart(tmp_path):
    store, _src, p1, _p2, s1, _s2, _su = _seed_projects(tmp_path)
    # Zero tasks exist in the database
    assert store.list_tasks() == []

    engine = CanvasEngine(store)
    blank = engine.create_canvas(
        task_id=None,
        title="临时调研",
        graph=CanvasGraph(
            nodes=[
                CanvasNode(id="note1", type="note", data={"text": "这台机器先不装向量服务"}, position={"x": 0, "y": 0}),
                CanvasNode(id="out1", type="context", label="一次性交流", position={"x": 200, "y": 0}),
            ],
            edges=[CanvasEdge(source="note1", target="out1", type="include")],
        ),
    )
    assert blank["task_id"] is None
    assert blank["project_id"] is None

    # Preview standalone canvas: no amh-task tag, no "继续当前任务"
    previews = ContextPreviewService(store)
    prev = previews.preview(
        ContextPreviewRequest(
            canvas_id=blank["id"],
            canvas_revision=1,
            output_node_id="out1",
            budget_tokens=4000,
        )
    )
    assert "临时调研" in prev["text"]
    assert "amh-task:" not in prev["text"]
    assert "继续当前任务" not in prev["text"]

    # Remote processing on unattributed draft is forbidden
    with pytest.raises(PermissionError, match="REMOTE_DISABLED"):
        previews.preview(
            ContextPreviewRequest(
                canvas_id=blank["id"],
                canvas_revision=1,
                output_node_id="out1",
                budget_tokens=4000,
                use_llm=True,
            )
        )

    # Commit standalone snapshot
    snap1 = previews.commit(prev["preview_id"], prev["input_hash"], prev["content_hash"], request_id="snap-1")
    assert snap1["task_id"] is None
    assert snap1["input"]["canvas_id"] == blank["id"]
    assert snap1["input"]["output_node_id"] == "out1"
    assert snap1["input"]["parent_handoff_id"] is None

    # Another standalone canvas has its own independent parent chain
    other = engine.create_canvas(
        task_id=None,
        title="另一张草稿",
        graph=CanvasGraph(
            nodes=[
                CanvasNode(id="n2", type="note", data={"text": "独立内容"}, position={"x": 0, "y": 0}),
                CanvasNode(id="o2", type="context", label="输出", position={"x": 200, "y": 0}),
            ],
            edges=[CanvasEdge(source="n2", target="o2", type="include")],
        ),
    )
    prev_other = previews.preview(
        ContextPreviewRequest(canvas_id=other["id"], canvas_revision=1, output_node_id="o2", budget_tokens=4000)
    )
    snap_other = previews.commit(prev_other["preview_id"], prev_other["input_hash"], prev_other["content_hash"])
    assert snap_other["input"]["parent_handoff_id"] is None

    # Second snapshot on first canvas chains to snap1 (not snap_other!)
    prev2 = previews.preview(
        ContextPreviewRequest(canvas_id=blank["id"], canvas_revision=1, output_node_id="out1", budget_tokens=4000)
    )
    snap2 = previews.commit(prev2["preview_id"], prev2["input_hash"], prev2["content_hash"])
    assert snap2["input"]["parent_handoff_id"] == snap1["id"]

    # Restart store and confirm recovery
    store.close()
    reopened = SQLiteStore(tmp_path / "amh.db")
    reloaded = CanvasEngine(reopened).get_canvas(blank["id"])
    assert reloaded is not None and reloaded["title"] == "临时调研"
    assert reopened.get_handoff(snap1["id"]) is not None
    reopened.close()


def test_stage1_association_conflict_no_orphan_task_and_detach_private_memory(tmp_path):
    store, _src, p1, p2, s1, s2, _su = _seed_projects(tmp_path)
    store.insert_events(
        s1,
        [
            AgentEvent(
                source="pi",
                source_session_id="s1",
                sequence_no=0,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="user.message",
                actor="user",
                payload={"content": "本项目优先本地全文检索"},
            )
        ],
    )
    ev1 = store.materialize_session_events(s1)[0][0]
    engine = CanvasEngine(store)

    # First attributed source infers project_id on blank canvas
    c = engine.create_canvas(
        title="探索画布",
        graph=CanvasGraph(
            nodes=[
                CanvasNode(id="ex1", type="excerpt", data={"event_ids": [ev1["id"]]}, position={"x": 0, "y": 0}),
                CanvasNode(id="out1", type="context", label="输出", position={"x": 200, "y": 0}),
            ],
            edges=[CanvasEdge(source="ex1", target="out1", type="include")],
        ),
    )
    assert c["project_id"] == p1
    assert c["task_id"] is None

    # Revision conflict during create_task must NOT leave an orphan task!
    with pytest.raises(CanvasError) as exc:
        engine.associate_canvas(
            c["id"],
            CanvasAssociationRequest(
                base_revision=999,
                create_task=CanvasCreateTaskInput(title="孤立任务测试", session_ids=[s1]),
            ),
        )
    assert exc.value.code == "REVISION_CONFLICT"
    assert store.list_tasks() == []

    # Take a standalone snapshot before association
    previews = ContextPreviewService(store)
    p_before = previews.preview(ContextPreviewRequest(canvas_id=c["id"], canvas_revision=1, output_node_id="out1"))
    snap_before = previews.commit(p_before["preview_id"], p_before["input_hash"], p_before["content_hash"])
    assert snap_before["task_id"] is None

    # Create & associate task atomically
    assoc = engine.associate_canvas(
        c["id"],
        CanvasAssociationRequest(
            base_revision=1,
            create_task=CanvasCreateTaskInput(title="全文检索任务", objective="落地 FTS5", session_ids=[s1]),
            request_id="assoc-1",
        ),
    )
    task_id = assoc["task_id"]
    assert task_id is not None
    assert assoc["canvas"]["current_revision"] == 2
    assert assoc["canvas"]["task_id"] == task_id
    # Old revision preserves original null task_id
    rev1 = engine.get_canvas(c["id"], revision=1)
    assert rev1["task_id"] is None
    # Old snapshot is immutable (does not retroactively acquire task_id)
    assert store.get_handoff(snap_before["id"])["task_id"] is None

    # Add a task-private memory to the canvas
    mem_engine = MemoryEngine(store)
    task_mem = mem_engine.create_memory(
        scope="task",
        scope_id=task_id,
        kind="constraint",
        subject="private.rule",
        content="仅本任务私有约束",
        evidence=[{"session_id": s1, "event_id": ev1["id"], "role": "user", "quote": "本项目优先本地全文检索"}],
    )
    task_mem = mem_engine.review_memory(task_mem["id"], action="confirm", expected_revision=1)
    c_with_mem = engine.save_canvas(
        c["id"],
        CanvasSaveRequest(
            base_revision=2,
            nodes=[
                CanvasNode(id="ex1", type="excerpt", data={"event_ids": [ev1["id"]]}, position={"x": 0, "y": 0}),
                CanvasNode(id="m1", type="memory", data={"memory_id": task_mem["id"], "revision": 1}, position={"x": 0, "y": 100}),
                CanvasNode(id="out1", type="context", label="输出", position={"x": 200, "y": 0}),
            ],
            edges=[
                CanvasEdge(source="ex1", target="out1", type="include"),
                CanvasEdge(source="m1", target="out1", type="include"),
            ],
        ),
    )
    assert c_with_mem["current_revision"] == 3

    # Detach without remove_invalid_refs must fail with INVALID_REFS_ON_ASSOCIATION and NOT promote memory
    with pytest.raises(CanvasError) as exc2:
        engine.associate_canvas(c["id"], CanvasAssociationRequest(base_revision=3, detach=True))
    assert exc2.value.code == "INVALID_REFS_ON_ASSOCIATION"
    assert exc2.value.details["invalid_refs"][0]["node_id"] == "m1"
    assert mem_engine.get_memory(task_mem["id"])["scope"] == "task"

    # Detach with remove_invalid_refs=True removes m1 cleanly
    detached = engine.associate_canvas(
        c["id"], CanvasAssociationRequest(base_revision=3, detach=True, remove_invalid_refs=True)
    )
    assert detached["canvas"]["task_id"] is None
    assert detached["removed_node_ids"] == ["m1"]
    assert mem_engine.get_memory(task_mem["id"])["scope"] == "task"


# ---------------------------------------------------------------------------
# Stage 2: Shared Sources, Structured Attempts & Policy Revocation
# ---------------------------------------------------------------------------

def test_stage2_structured_attempts_textless_tool_error_and_budget(tmp_path):
    store, _src, p1, _p2, s1, _s2, _su = _seed_projects(tmp_path)
    t0 = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    store.insert_events(
        s1,
        [
            # Paired call + textless error with exit_code=1
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=0, timestamp=t0,
                type="tool.call", actor="assistant", tool_name="shell", tool_call_id="c1",
                payload={"command": "init-fts", "condition": "首次启动"},
            ),
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=1, timestamp=t0 + timedelta(seconds=1),
                type="tool.error", actor="tool", tool_name="shell", tool_call_id="c1",
                payload={"exit_code": 1, "error": "missing table"},
            ),
            # Repeated identical failure under same condition -> should merge count=2
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=2, timestamp=t0 + timedelta(seconds=2),
                type="tool.call", actor="assistant", tool_name="shell", tool_call_id="c2",
                payload={"command": "init-fts", "condition": "首次启动"},
            ),
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=3, timestamp=t0 + timedelta(seconds=3),
                type="tool.error", actor="tool", tool_name="shell", tool_call_id="c2",
                payload={"exit_code": 1, "error": "missing table"},
            ),
            # Unmatched tool.call -> outcome must be unknown, NEVER succeeded
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=4, timestamp=t0 + timedelta(seconds=4),
                type="tool.call", actor="assistant", tool_name="shell", tool_call_id="c3",
                payload={"command": "run-migration"},
            ),
        ],
    )
    from services.core.api.compression import Compression, Selection
    preview = Compression(store, None).prepare(Selection(sessions=[s1], purpose="context"))
    assert "exit_code=1" in preview["text"] and "missing table" in preview["text"]
    assert not preview["allowed"]

    events, _cov = store.materialize_session_events(s1)
    # Textless tool.error must NOT be filtered out by segment_events
    segments, coverage = segment_events(events)
    assert coverage["processed_events"] == len(events)
    assert len(segments) >= 1

    attempts = pair_attempts(events)
    failed = [a for a in attempts if a["outcome"] == "failed"]
    unknown = [a for a in attempts if a["outcome"] == "unknown"]
    assert len(failed) == 1
    assert failed[0]["count"] == 2
    assert "exit_code=1" in failed[0]["observed"]
    assert len(unknown) == 1
    assert unknown[0]["action"] == "run-migration"

    # Tiny budget returns BUDGET_TOO_SMALL with minimum_required_tokens
    c = CanvasEngine(store).create_canvas(
        title="故障画布",
        project_id=p1,
        graph=CanvasGraph(
            nodes=[
                CanvasNode(id="sess1", type="session", data={"session_id": s1}, position={"x": 0, "y": 0}),
                CanvasNode(id="out1", type="context", label="排查交接", position={"x": 200, "y": 0}),
            ],
            edges=[CanvasEdge(source="sess1", target="out1", type="include")],
        ),
    )
    previews = ContextPreviewService(store)
    with pytest.raises(ContextError) as exc:
        previews.preview(
            ContextPreviewRequest(canvas_id=c["id"], canvas_revision=1, output_node_id="out1", budget_tokens=5)
        )
    assert exc.value.code == "BUDGET_TOO_SMALL"
    assert exc.value.details["minimum_required_tokens"] > 5

    # Normal preview includes structured attempts and revocation invalidates cache
    store.set_setting("project_policies", {p1: {"allow_remote": True}})
    prev = previews.preview(
        ContextPreviewRequest(canvas_id=c["id"], canvas_revision=1, output_node_id="out1", budget_tokens=4000)
    )
    assert len(prev["attempts"]) == 2
    # Revoke policy -> cached preview becomes stale
    store.set_setting("project_policies", {p1: {"allow_remote": False}})
    with pytest.raises(ContextError) as stale_exc:
        previews.commit(prev["preview_id"], prev["input_hash"], prev["content_hash"])
    assert stale_exc.value.code == "STALE_PREVIEW"


# ---------------------------------------------------------------------------
# Stage 3: Memory Compression (New Fields, One-Off Filter, Canvas Source)
# ---------------------------------------------------------------------------

def test_stage3_memory_compression_new_fields_one_off_and_canvas_source(tmp_path):
    store, _src, p1, _p2, s1, _s2, _su = _seed_projects(tmp_path)
    t0 = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    store.insert_events(
        s1,
        [
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=0, timestamp=t0,
                type="user.message", actor="user",
                payload={"content": "本次偏好先用精简输出。以后这个项目默认优先本地全文检索。"},
            ),
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=1, timestamp=t0 + timedelta(seconds=1),
                type="user.message", actor="user",
                payload={"content": "排除的机密约束：不要暴露内部密钥"},
            ),
        ],
    )
    evs = store.materialize_session_events(s1)[0]
    ev_keep, ev_exclude = evs[0], evs[1]

    # Standalone project canvas with exclusion + manual note
    canvas = CanvasEngine(store).create_canvas(
        title="记忆提取画布",
        project_id=p1,
        graph=CanvasGraph(
            nodes=[
                CanvasNode(id="s_all", type="session", data={"session_id": s1}, position={"x": 0, "y": 0}),
                CanvasNode(id="ex_bad", type="excerpt", data={"event_ids": [ev_exclude["id"]]}, position={"x": 0, "y": 100}),
                CanvasNode(id="note1", type="note", data={"text": "本项目决定采用 SQLite FTS5"}, position={"x": 0, "y": 200}),
                CanvasNode(id="out1", type="context", label="输出", position={"x": 200, "y": 0}),
            ],
            edges=[
                CanvasEdge(source="s_all", target="out1", type="include"),
                CanvasEdge(source="ex_bad", target="out1", type="exclude"),
                CanvasEdge(source="note1", target="out1", type="include"),
            ],
        ),
    )

    mem_engine = MemoryEngine(store)
    est = mem_engine.estimate_run(
        MemoryRunRequest(canvas_id=canvas["id"], canvas_revision=1, output_node_id="out1", mode="local")
    )
    assert est["event_count"] == 2  # ev_keep + note1 (ev_exclude was excluded!)

    run = mem_engine.create_run(
        MemoryRunRequest(canvas_id=canvas["id"], canvas_revision=1, output_node_id="out1", mode="local")
    )
    assert run["status"] == "succeeded"

    listed = mem_engine.list_memories(project_id=p1)["items"]
    contents = [m["content"] for m in listed]
    # Excluded event must NEVER leak into extracted memories
    assert all("内部密钥" not in c for c in contents)
    # One-off request ("本次偏好") must NOT be promoted to preference
    assert not any(m["kind"] == "preference" and "本次偏好" in m["content"] for m in listed)
    # Long-term preference & note decision extracted with new guidance fields
    assert any("本地全文检索" in c for c in contents)
    note_mem = next(m for m in listed if "SQLite FTS5" in m["content"])
    assert note_mem["applies_when"] == "本项目"
    assert note_mem["future_effect"] is not None
    # Note evidence is marked as human, not forged as user session
    assert note_mem["evidence"][0]["role"] == "human"
    assert note_mem["evidence"][0]["event_id"] is None

    # Unattributed draft canvas: persist=True fails, persist=False previews locally without DB writes
    draft = CanvasEngine(store).create_canvas(
        title="未归属草稿",
        graph=CanvasGraph(
            nodes=[
                CanvasNode(id="n1", type="note", data={"text": "本项目决定保留本地索引"}, position={"x": 0, "y": 0}),
                CanvasNode(id="o1", type="context", label="输出", position={"x": 200, "y": 0}),
            ],
            edges=[CanvasEdge(source="n1", target="o1", type="include")],
        ),
    )
    with pytest.raises(ValueError, match="unattributed draft"):
        mem_engine.create_run(
            MemoryRunRequest(canvas_id=draft["id"], canvas_revision=1, output_node_id="o1", persist=True)
        )
    preview_res = mem_engine.create_run(
        MemoryRunRequest(canvas_id=draft["id"], canvas_revision=1, output_node_id="o1", persist=False)
    )
    assert preview_res["preview_only"] is True
    assert len(preview_res["candidates"]) == 1


# ---------------------------------------------------------------------------
# Stage 4: Purpose Tags & Object Search
# ---------------------------------------------------------------------------

def test_stage4_tags_aliases_merge_undo_and_search_zero_llm(tmp_path):
    store, _src, p1, p2, s1, s2, _su = _seed_projects(tmp_path)
    t1 = store.create_task(Task(title="修复全文索引缺表", objective="初始化 FTS5 全文索引报错缺少表，执行迁移后恢复", project_id=p1))
    t2 = store.create_task(Task(title="跨项目任务", objective="同样是全文索引报错", project_id=p2))

    mem_engine = MemoryEngine(store)
    m1 = mem_engine.create_memory(
        scope="project", scope_id=p1, kind="decision", subject="search.backend",
        content="本项目优先使用 SQLite FTS5 本地全文检索",
        applies_when="本项目",
        future_effect="下次给检索方案时先评估现有索引",
        evidence=[{"role": "human", "quote": "优先本地全文检索"}],
    )
    m1 = mem_engine.review_memory(m1["id"], action="confirm", expected_revision=1)
    # Create a rejected/superseded memory that must NEVER appear in search
    m_old = mem_engine.create_memory(
        scope="project", scope_id=p1, kind="decision", subject="search.old",
        content="旧结论：使用外部向量检索索引",
        evidence=[{"role": "human", "quote": "旧结论"}],
    )
    m_old = mem_engine.review_memory(m_old["id"], action="reject", expected_revision=1)

    llm = FakeLLM([])
    tags = TagService(store, llm=llm)

    # Local suggest on task t1
    res = tags.suggest_tags(TagSuggestRequest(object_type="task", object_id=t1, mode="local"))
    assert 1 <= len(res["bindings"]) <= 5
    purpose_binding = next(b for b in res["bindings"] if b["dimension"] == "purpose")
    assert purpose_binding["display_name"] in {"排查故障", "选择检索方案"}

    # Reject one suggested binding and re-run: must NOT re-recommend for same version
    rejected_id = purpose_binding["id"]
    tags.review_tag(TagReviewRequest(action="reject", binding_id=rejected_id))
    rerun = tags.suggest_tags(TagSuggestRequest(object_type="task", object_id=t1, mode="local"))
    assert rerun["skipped_rejected"] >= 1

    # Manual tag immediately confirmed; add alias & merge + undo_merge
    m_tag_a = tags.create_tag(scope="project", scope_id=p1, dimension="topic", display_name="全文检索", aliases=["FTS5"])
    m_tag_b = tags.create_tag(scope="project", scope_id=p1, dimension="topic", display_name="全文搜索")
    tags.review_tag(TagReviewRequest(action="add_manual", object_type="memory", object_id=m1["id"], tag_id=m_tag_b["id"]))
    tags.review_tag(TagReviewRequest(action="add_manual", object_type="task", object_id=t1, dimension="purpose", display_name="排查故障"))
    tags.review_tag(TagReviewRequest(action="add_manual", object_type="task", object_id=t1, dimension="tool", display_name="SQLite"))

    # Merge 全文搜索 -> 全文检索
    merged = tags.review_tag(TagReviewRequest(action="merge", tag_id=m_tag_b["id"], target_tag_id=m_tag_a["id"]))
    merge_id = merged["merge_id"]
    assert merged["source"]["status"] == "merged"
    # Now m1 is tagged with 全文检索 and searchable by alias "fts5" (case-insensitive)
    search_alias = tags.search_objects(query="fts5", project_id=p1)
    assert any(item["object_id"] == m1["id"] for item in search_alias["items"])
    # Short 2-char Chinese query ("索引") works without relying solely on trigram
    search_short = tags.search_objects(query="索引", project_id=p1)
    assert any(item["object_id"] == t1 for item in search_short["items"])
    # Cross-project isolation: t2 (p2) must NOT appear when searching p1
    assert all(item["object_id"] != t2 for item in search_short["items"])
    # Rejected memory m_old must NOT appear
    assert all(item["object_id"] != m_old["id"] for item in search_short["items"])
    # Same-dimension OR, cross-dimension AND
    search_combo = tags.search_objects(project_id=p1, purpose_tags=["排查故障", "不存在用途"], tool_tags=["sqlite"])
    assert [item["object_id"] for item in search_combo["items"]] == [t1]
    # Zero LLM calls during search!
    assert len(llm.calls) == 0

    # Undo merge restores source tag and binding
    undone = tags.review_tag(TagReviewRequest(action="undo_merge", merge_id=merge_id))
    assert undone["source"]["status"] == "active"
    m1_tags = tags.list_object_tags("memory", m1["id"])
    assert any(b["tag_id"] == m_tag_b["id"] for b in m1_tags)


# ---------------------------------------------------------------------------
# REST API, MCP Authorization & Migration 006 -> 009
# ---------------------------------------------------------------------------

def test_rest_api_and_mcp_standalone_authorization(tmp_path):
    store, _src, p1, p2, s1, _s2, _su = _seed_projects(tmp_path)
    client = TestClient(create_app(store, auth_enabled=False))

    # Create standalone unattributed draft + project canvas via REST
    r_draft = client.post(
        "/api/v1/canvases",
        json={
            "title": "草稿A",
            "graph": {
                "nodes": [
                    {"id": "n1", "type": "note", "data": {"text": "草稿备注"}, "position": {"x": 0, "y": 0}},
                    {"id": "o1", "type": "context", "label": "输出", "data": {}, "position": {"x": 200, "y": 0}},
                ],
                "edges": [{"source": "n1", "target": "o1", "type": "include"}],
            },
        },
    )
    assert r_draft.status_code == 201
    draft_id = r_draft.json()["id"]

    r_proj = client.post(
        "/api/v1/canvases",
        json={
            "project_id": p1,
            "title": "项目画布B",
            "graph": {
                "nodes": [
                    {"id": "n1", "type": "note", "data": {"text": "项目备注"}, "position": {"x": 0, "y": 0}},
                    {"id": "o1", "type": "context", "label": "输出", "data": {}, "position": {"x": 200, "y": 0}},
                ],
                "edges": [{"source": "n1", "target": "o1", "type": "include"}],
            },
        },
    )
    assert r_proj.status_code == 201
    proj_canvas_id = r_proj.json()["id"]

    # GET /canvases/page registered before /{canvas_id}
    page_unassoc = client.get("/api/v1/canvases/page", params={"unassociated": True, "q": "草稿"})
    assert page_unassoc.status_code == 200
    assert [item["id"] for item in page_unassoc.json()["items"]] == [draft_id]

    # Standalone context preview + commit via REST
    prev_resp = client.post(
        "/api/v1/contexts/preview",
        json={"canvas_id": proj_canvas_id, "canvas_revision": 1, "output_node_id": "o1", "budget_tokens": 4000},
    )
    assert prev_resp.status_code == 200
    p_data = prev_resp.json()
    commit_resp = client.post(
        "/api/v1/contexts/commit",
        json={"preview_id": p_data["preview_id"], "input_hash": p_data["input_hash"], "content_hash": p_data["content_hash"]},
    )
    assert commit_resp.status_code == 201
    handoff_id = commit_resp.json()["id"]

    # MCP checks: allows p1 canvas & handoff, denies unattributed draft & p2
    store.set_setting("mcp_policy", {"project_ids": [p1], "read_only": True})
    mcp = MCPReadOnlyServer(store)
    mcp_list = mcp.call("list_canvases", {"project_id": p1})
    assert [item["id"] for item in mcp_list["items"]] == [proj_canvas_id]
    assert mcp.call("get_canvas", {"canvas_id": proj_canvas_id})["project_id"] == p1
    assert mcp.call("get_handoff", {"handoff_id": handoff_id})["id"] == handoff_id

    # Unattributed draft is denied via MCP
    with pytest.raises(Exception):
        mcp.call("get_canvas", {"canvas_id": draft_id})
    with pytest.raises(Exception):
        mcp.call("preview_context", {"canvas_id": draft_id, "canvas_revision": 1, "output_node_id": "o1"})
    # Task-only / disallowed write tools remain blocked
    with pytest.raises(Exception):
        mcp.call("review_tags", {})


def test_migration_from_v06_to_v09_preserves_data_and_backfills_project(tmp_path):
    """Build a genuine v006 SQLite DB, then upgrade via SQLiteStore to v009."""
    from importlib import resources
    from services.core.database.schema import SCHEMA_SQL

    db_path = tmp_path / "v06.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL)
    conn.execute("INSERT INTO schema_migrations(version) VALUES (1)")
    for ver in range(2, 7):
        sql = resources.files("services.core.database.migrations").joinpath(f"{ver:03d}_v{ver:02d}.sql").read_text(encoding="utf-8")
        conn.executescript(sql)
        conn.execute("INSERT INTO schema_migrations(version) VALUES (?)", (ver,))
    # Seed v06 data: project, task, canvas, revision, handoff, handoff_inputs, memory_run
    conn.execute("INSERT INTO projects(id,name,canonical_root) VALUES ('p1','proj1','/tmp/p1')")
    conn.execute("INSERT INTO tasks(id,title,objective,project_id) VALUES ('t1','Task 1','Obj','p1')")
    conn.execute("INSERT INTO canvases(id,task_id,title,current_revision) VALUES ('c1','t1','Canvas 1',1)")
    conn.execute("INSERT INTO canvas_revisions(canvas_id,revision,graph_json,graph_hash) VALUES ('c1',1,'{\"nodes\":[],\"edges\":[]}','gh1')")
    conn.execute(
        "INSERT INTO handoffs(id,task_id,package_version,content_json,content_markdown,kind,save_seq) VALUES ('h1','t1',2,'{}','# md','manual',1)"
    )
    conn.execute(
        "INSERT INTO handoff_inputs(handoff_id,canvas_id,canvas_revision,output_node_id,input_hash,content_hash) VALUES ('h1','c1',1,'o1','ih1','ch1')"
    )
    conn.execute(
        "INSERT INTO memory_runs(id,task_id,selections_json,mode,status) VALUES ('mr1','t1','[]','local','succeeded')"
    )
    conn.commit()
    conn.close()

    # Open with SQLiteStore -> runs migrations 007, 008, 009
    store = SQLiteStore(db_path)
    assert store.schema_version() == SCHEMA_VERSION == 9
    c = CanvasEngine(store).get_canvas("c1")
    assert c["project_id"] == "p1"
    assert c["task_id"] == "t1"
    h = store.get_handoff("h1")
    assert h["project_id"] == "p1"
    assert h["content_markdown"] == "# md"
    assert h["input"]["input_hash"] == "ih1"
    mr = MemoryEngine(store).get_run("mr1")
    assert mr["project_id"] == "p1"
    # Backup file was created before migration
    backups = list(tmp_path.glob("v06.db.backup-v6-*"))
    assert len(backups) == 1
    store.close()


# ---------------------------------------------------------------------------
# Review Regressions (P0 #1-#3, P1 #4/#6/#7, P2 #8, Recovery/Verification)
# ---------------------------------------------------------------------------

def test_p0_tag_suggest_blocks_cross_project_events_before_llm(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    store, _src, p1, p2, s1, s2, _su = _seed_projects(tmp_path)
    store.set_setting("project_policies", {p1: {"allow_remote": True}, p2: {"allow_remote": False}})
    t_a = store.create_task(Task(title="A", objective="task A", project_id=p1))
    store.insert_events(
        s2,
        [
            AgentEvent(
                source="pi", source_session_id="s2", sequence_no=0,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="user.message", actor="user",
                payload={"content": "PROJECT_B_ONLY_SECRET"},
            )
        ],
    )
    ev_b = store.materialize_session_events(s2)[0][0]
    llm = FakeLLM([{"suggestions": []}])
    tags = TagService(store, llm=llm)
    with pytest.raises(Exception):
        tags.suggest_tags(TagSuggestRequest(object_type="task", object_id=t_a, event_ids=[ev_b["id"]], mode="remote"))
    assert len(llm.calls) == 0


def test_p0_partial_canvas_excerpt_does_not_leak_raw_payload(tmp_path):
    store, _src, p1, _p2, s1, _s2, _su = _seed_projects(tmp_path)
    store.insert_events(
        s1,
        [
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=0,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="command.exec", actor="tool", tool_name="shell",
                payload={"command": "run HIDDEN_SECRET_CMD", "content": "prefix ok then failed suffix"},
            )
        ],
    )
    ev = store.materialize_session_events(s1)[0][0]
    raw = ev["content_text"]
    start = raw.index("failed")
    end = start + len("failed")
    canvas = CanvasEngine(store).create_canvas(
        title="选段隔离测试",
        project_id=p1,
        graph=CanvasGraph(
            nodes=[
                CanvasNode(
                    id="ex1", type="excerpt",
                    data={"event_ids": [ev["id"]], "ranges": {ev["id"]: {"start": start, "end": end}}},
                    position={"x": 0, "y": 0},
                ),
                CanvasNode(id="out1", type="context", label="输出", position={"x": 200, "y": 0}),
            ],
            edges=[CanvasEdge(source="ex1", target="out1", type="include")],
        ),
    )
    prev = ContextPreviewService(store).preview(
        ContextPreviewRequest(canvas_id=canvas["id"], canvas_revision=1, output_node_id="out1", budget_tokens=4000)
    )
    assert "HIDDEN_SECRET_CMD" not in prev["text"]
    assert all("HIDDEN_SECRET_CMD" not in str(a) for a in prev["attempts"])


def test_p0_mid_preview_policy_revocation_and_note_sanitization(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    store, _src, p1, _p2, _s1, _s2, _su = _seed_projects(tmp_path)
    store.set_setting("project_policies", {p1: {"allow_remote": True}})
    canvas = CanvasEngine(store).create_canvas(
        title="脱敏与中途撤权",
        project_id=p1,
        graph=CanvasGraph(
            nodes=[
                CanvasNode(id="n1", type="note", data={"text": "配置一 api_key=sk-1234567890abcdef " + ("详情" * 80)}, position={"x": 0, "y": 0}),
                CanvasNode(id="n2", type="note", data={"text": "配置二 " + ("内容" * 80)}, position={"x": 0, "y": 100}),
                CanvasNode(id="n3", type="note", data={"text": "配置三 " + ("补充" * 80)}, position={"x": 0, "y": 200}),
                CanvasNode(id="out1", type="context", label="输出", position={"x": 200, "y": 0}),
            ],
            edges=[
                CanvasEdge(source="n1", target="out1", type="include"),
                CanvasEdge(source="n2", target="out1", type="include"),
                CanvasEdge(source="n3", target="out1", type="include"),
            ],
        ),
    )

    class RevokingOnFirstCallLLM:
        config = type("Config", (), {"model": "fake"})()

        def __init__(self):
            self.calls = []

        def complete_json(self, **kwargs):
            self.calls.append(kwargs)
            # Revoke project remote permission right after the first call!
            store.set_setting("project_policies", {p1: {"allow_remote": False}})
            return {"compressed": "压缩后配置一"}

    llm = RevokingOnFirstCallLLM()
    previews = ContextPreviewService(store)
    previews.context.llm = llm
    # Tight budget forces line compression on n1, n2, n3
    prev = previews.preview(
        ContextPreviewRequest(canvas_id=canvas["id"], canvas_revision=1, output_node_id="out1", budget_tokens=220, use_llm=True)
    )
    # Must stop immediately after 1st call — 2nd and 3rd calls must NOT happen!
    assert len(llm.calls) == 1
    assert prev["generation"]["remote_revoked"] is True
    # Raw secret must be redacted before reaching LLM
    assert "sk-1234567890abcdef" not in llm.calls[0]["user"]
    assert "[REDACTED]" in llm.calls[0]["user"]


def test_p1_cross_session_pairing_isolation_and_recovery_verification(tmp_path):
    store, _src, p1, _p2, s1, s2, _su = _seed_projects(tmp_path)
    t0 = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    # Session 1 and Session 2 both use tool_call_id="same-id"
    store.insert_events(
        s1,
        [
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=0, timestamp=t0,
                type="tool.call", actor="assistant", tool_name="shell", tool_call_id="same-id",
                payload={"command": "init-fts"},
            ),
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=1, timestamp=t0 + timedelta(seconds=1),
                type="tool.error", actor="tool", tool_name="shell", tool_call_id="same-id",
                payload={"exit_code": 1, "error": "missing table"},
            ),
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=2, timestamp=t0 + timedelta(seconds=2),
                type="tool.call", actor="assistant", tool_name="shell", tool_call_id="mig-1",
                payload={"command": "run-migration"},
            ),
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=3, timestamp=t0 + timedelta(seconds=3),
                type="tool.result", actor="tool", tool_name="shell", tool_call_id="mig-1",
                payload={"exit_code": 0, "content": "migration ok"},
            ),
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=4, timestamp=t0 + timedelta(seconds=4),
                type="tool.call", actor="assistant", tool_name="shell", tool_call_id="retry-1",
                payload={"command": "init-fts"},
            ),
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=5, timestamp=t0 + timedelta(seconds=5),
                type="tool.result", actor="tool", tool_name="shell", tool_call_id="retry-1",
                payload={"exit_code": 0, "content": "query returned results"},
            ),
        ],
    )
    store.insert_events(
        s2,
        [
            AgentEvent(
                source="pi", source_session_id="s2", sequence_no=0, timestamp=t0 + timedelta(milliseconds=500),
                type="tool.call", actor="assistant", tool_name="shell", tool_call_id="same-id",
                payload={"command": "B-command"},
            ),
        ],
    )
    all_events = store.materialize_session_events(s1)[0] + store.materialize_session_events(s2)[0]
    attempts = pair_attempts(all_events)
    a_fail = next(a for a in attempts if a["action"] == "init-fts" and a["outcome"] == "failed")
    b_unknown = next(a for a in attempts if a["action"] == "B-command")
    # Session B must remain unknown (NOT cross-paired with Session A's error!)
    assert b_unknown["outcome"] == "unknown"
    # Session A's failure links cause, recovery (migration), and verification (retry succeeded)!
    assert a_fail["cause"] == "缺少数据表"
    assert a_fail["recovery"] is not None and "run-migration" in a_fail["recovery"]
    assert a_fail["verification"] is not None and "query returned results" in a_fail["verification"]
    assert len(a_fail["evidence"]["recovery"]) >= 1
    assert len(a_fail["evidence"]["verification"]) >= 1


def test_p1_memory_evidence_exact_offsets_and_p2_auto_fts_sync(tmp_path):
    store, _src, p1, _p2, s1, _s2, _su = _seed_projects(tmp_path)
    store.set_setting("project_policies", {p1: {"allow_remote": True}})
    raw_content = "前言说明文字。本项目决定仅使用本地全文检索方案。后续补充文字。"
    store.insert_events(
        s1,
        [
            AgentEvent(
                source="pi", source_session_id="s1", sequence_no=0,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="user.message", actor="user",
                payload={"content": raw_content},
            )
        ],
    )
    ev = store.materialize_session_events(s1)[0][0]
    # Select a partial slice starting at index 7
    slice_start = raw_content.index("本项目决定")
    slice_end = slice_start + len("本项目决定仅使用本地全文检索方案。")
    canvas = CanvasEngine(store).create_canvas(
        title="偏移校验画布",
        project_id=p1,
        graph=CanvasGraph(
            nodes=[
                CanvasNode(
                    id="ex1", type="excerpt",
                    data={"event_ids": [ev["id"]], "ranges": {ev["id"]: {"start": slice_start, "end": slice_end}}},
                    position={"x": 0, "y": 0},
                ),
                CanvasNode(id="out1", type="context", label="输出", position={"x": 200, "y": 0}),
            ],
            edges=[CanvasEdge(source="ex1", target="out1", type="include")],
        ),
    )
    quote = "仅使用本地全文检索方案"
    llm = FakeLLM([
        {
            "candidates": [
                {
                    "kind": "decision",
                    "content": "本项目仅使用本地全文检索方案",
                    "applies_when": "本项目",
                    "future_effect": "优先评估本地索引",
                    "evidence": [{"event_id": ev["id"], "quote": quote}],
                }
            ]
        }
    ])
    mem_engine = MemoryEngine(store, llm=llm)
    run = mem_engine.create_run(
        MemoryRunRequest(canvas_id=canvas["id"], canvas_revision=1, output_node_id="out1", mode="remote"),
        remote_allowed=True,
    )
    assert run["status"] == "succeeded"
    mem = mem_engine.list_memories(project_id=p1)["items"][0]
    ev_row = mem["evidence"][0]
    assert raw_content[ev_row["start_offset"] : ev_row["end_offset"]] == quote

    # Confirming memory auto-syncs objects_fts without calling suggest_tags or rebuild_search_index
    mem_engine.review_memory(mem["id"], action="confirm", expected_revision=1)
    tags = TagService(store)
    found = tags.search_objects(query="本地全文检索", project_id=p1)
    assert any(item["object_id"] == mem["id"] for item in found["items"])


def test_global_preference_stays_local_under_budget_pressure(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    store, _, project, *_ = _seed_projects(tmp_path)
    store.set_setting("project_policies", {project: {"allow_remote": True}})
    pref = MemoryEngine(store).create_memory(
        scope="global", scope_id="global", kind="preference", subject="local",
        content="LOCAL_PREF " + "x" * 3500, state="confirmed",
    )
    canvas = CanvasEngine(store).create_canvas(
        title="local", project_id=project,
        graph=CanvasGraph(
            nodes=[
                CanvasNode(id="m", type="memory", data={"memory_id": pref["id"], "revision": 1}),
                CanvasNode(id="n", type="note", data={"text": "PUBLIC_NOTE " + "z" * 3500}),
                CanvasNode(id="o", type="context"),
            ],
            edges=[CanvasEdge(source=n, target="o") for n in ("m", "n")],
        ),
    )
    service = ContextPreviewService(store)
    fake = FakeLLM([])
    service.context.llm = fake
    result = service.preview(ContextPreviewRequest(
        canvas_id=canvas["id"], canvas_revision=1, output_node_id="o", use_llm=True, budget_tokens=350,
    ))
    assert "LOCAL_PREF" in result["text"]
    assert fake.calls and all("PUBLIC_NOTE" in call["user"] for call in fake.calls)


@pytest.mark.parametrize("start,end", [(0, 0), (4, 2), (100, 110)])
def test_empty_excerpt_drops_payload_but_keeps_textless_errors(tmp_path, start, end):
    store, _, project, _, sid, *_ = _seed_projects(tmp_path)
    store.insert_events(sid, [
        AgentEvent(source="pi", source_session_id="s1", sequence_no=i, timestamp=datetime.now(timezone.utc),
                   type="tool.error", actor="tool", payload=payload)
        for i, payload in enumerate([{"content": "failed", "command": "HIDDEN"}, {"exit_code": 9}])
    ])
    first, second = store.materialize_session_events(sid)[0]
    engine = CanvasEngine(store)
    canvas = engine.create_canvas(title="empty", project_id=project, graph=CanvasGraph(
        nodes=[
            CanvasNode(id="ex", type="excerpt", data={
                "event_ids": [first["id"], second["id"]], "ranges": {first["id"]: {"start": start, "end": end}},
            }),
            CanvasNode(id="o", type="context"),
        ], edges=[CanvasEdge(source="ex", target="o")],
    ))
    resolved = engine.resolve_output_sources(canvas["id"], 1, "o")
    assert [e["id"] for e in resolved["raw_events"]] == [second["id"]]
    assert "HIDDEN" not in str(pair_attempts(resolved["raw_events"]))


def test_retry_requires_matching_conditions_and_separates_recurrence():
    events = [
        dict(id=str(i), session_id="s", sequence_no=i, event_type="command.exec",
             content_text="failed" if code else "ok", payload=dict(command=cmd, exit_code=code, env=env))
        for i, (cmd, code, env) in enumerate([
            ("test", 1, "prod"), ("pwd", 0, "prod"), ("test", 0, "dev"), ("test", 1, "prod"),
            ("test", 0, "prod"), ("test", 1, "prod"),
        ])
    ]
    failure = pair_attempts(events[:4])[0]
    assert failure["recovery_status"] == "failed_again"
    assert not failure["recovery"] and not failure["verification"]
    old, new = [a for a in pair_attempts(events) if a["outcome"] == "failed"]
    assert old["evidence"]["verification"] == ["4"] and not old["recovery"]
    assert new["recovery_status"] == "unresolved" and not new["verification"]


def test_search_old_objects_and_batch_task_tags(tmp_path):
    store, _, project, *_ = _seed_projects(tmp_path)
    tags = TagService(store)
    memory = MemoryEngine(store)
    for i in range(501):
        title = "rareuniqueterm" if i == 0 else f"other{i}"
        task_id = store.create_task(Task(title=title, project_id=project))
        memory.create_memory(scope="project", scope_id=project, kind="fact", subject=title,
                             content=title, state="confirmed")
        if i == 0:
            oldest = task_id
    assert tags.search_objects(query="rareuniqueterm", project_id=project)["total"] == 2
    tags.review_tag(TagReviewRequest(action="add_manual", object_type="task", object_id=task_id,
                                    dimension="purpose", display_name="批量测试"))
    assert not tags.list_object_tags_batch("task", [oldest])[oldest]
    with TestClient(create_app(store, auth_enabled=False)) as client:
        assert "tags" not in client.get("/api/v1/tasks?limit=1").json()[0]
        rows = client.get("/api/v1/tasks?include_tags=true").json()
        assert next(row for row in rows if row["id"] == task_id)["tags"] == tags.list_object_tags("task", task_id)


def test_redacted_model_quote_keeps_event_without_invented_offsets(tmp_path):
    store, _, project, _, sid, *_ = _seed_projects(tmp_path)
    raw = "决定使用 api_key=FAKE_DEMO_SECRET_LONG 作为示例"
    store.insert_events(sid, [AgentEvent(
        source="pi", source_session_id="s1", sequence_no=0, timestamp=datetime.now(timezone.utc),
        type="user.message", actor="user", payload={"content": raw},
    )])
    # Simulate a legacy row predating the current ingestion sanitizer.
    with store._lock, store._write_tx():
        store.conn.execute("UPDATE events SET content_text=? WHERE session_id=?", (raw, sid))
    event = store.materialize_session_events(sid)[0][0]
    quote = "api_key=[REDACTED] 作为示例"
    fake = FakeLLM([{"candidates": [{"kind": "decision", "content": "使用脱敏示例",
                                    "evidence": [{"event_id": event["id"], "quote": quote}]}]}])
    memory = MemoryEngine(store, llm=fake)
    segment = segment_events([event])[0][0]
    candidates, _ = memory._remote_extract_segment(segment, project_id=project)
    assert "FAKE_DEMO" not in fake.calls[0]["user"]
    result = memory.create_memory(scope="project", scope_id=project, kind="decision", subject="example",
                                  content="使用脱敏示例", evidence=candidates[0]["evidence"])
    evidence = result["evidence"][0]
    assert evidence["event_id"] == event["id"] and evidence["quote"] == quote
    assert evidence["start_offset"] is None and evidence["end_offset"] is None


def test_manual_compression_isolated_archive_and_run(tmp_path, monkeypatch):
    from services.core.api.compression import Compression, Execution, Selection

    store, _, p1, _, sid, other, _ = _seed_projects(tmp_path)
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    store.set_setting("project_policies", {p1: {"allow_remote": True}})
    def event(n, text):
        return AgentEvent(source="pi", source_session_id="s1", sequence_no=n, timestamp=datetime.now(timezone.utc),
                          type="user.message", actor="user", payload={"content": text})
    store.insert_events(sid, [event(1, "最初采用 A"), event(2, "改为 B")])
    llm = FakeLLM([{"content": "最终采用 B"}])
    engine = Compression(store, llm)
    body = Selection(sessions=[sid], purpose="memory")
    plan = engine.prepare(body)
    assert plan["allowed"] and not llm.calls and "改为 B" in plan["text"]
    with pytest.raises(ValueError):
        engine.prepare(Selection(sessions=[sid, other], purpose="context"))
    request = Execution(**body.model_dump(), fingerprint=plan["fingerprint"])
    assert engine.execute(request)["content"] == "最终采用 B"
    assert len(llm.calls) == 1 and engine.history() == []
    store.set_setting("project_policies", {})
    with pytest.raises(PermissionError):
        engine.execute(request)
    store.insert_events(sid, [event(3, "后来改为 C")])
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        engine.execute(request)
    assert len(llm.calls) == 1
    app = create_app(store, auth_enabled=False)
    with TestClient(app) as client:
        url = "/api/v1/compression"
        response = client.post(url + "/preview", json=dict(sessions=[sid], purpose="capability", start=2, end=2))
        assert response.status_code == 200
        assert "改为 B" in response.json()["text"] and "最初" not in response.json()["text"]
        snapshot = dict(title="副本", purpose="memory", source=sid, model="manual", content="内容", fingerprint=plan["fingerprint"])
        keys = [client.post(url + "/copies", json=snapshot).json()["id"] for _ in range(2)]
        assert keys[0] != keys[1]
        assert client.get(url + "/copies/" + keys[0]).json() == snapshot
        assert len(client.get(url + "/copies").json()) == 2
        assert store.conn.execute("SELECT count(*) FROM memories").fetchone()[0] == 0
        assert store.session_event_count(sid) == 3


def test_manual_compression_multibatch_and_canvas(tmp_path, monkeypatch):
    from services.core.api.compression import Compression, Execution, Selection
    import services.core.api.compression as compression

    store, _, p1, *_ = _seed_projects(tmp_path)
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    monkeypatch.setattr(compression, "CHUNK", 20)
    store.set_setting("project_policies", {p1: {"allow_remote": True}})
    canvas = CanvasEngine(store).create_canvas(title="材料", project_id=p1, graph=CanvasGraph(
        nodes=[CanvasNode(id="a", type="note", data={"text": "a" * 25}), CanvasNode(id="b", type="context"),
               CanvasNode(id="c", type="note", data={"text": "未连接"})],
        edges=[CanvasEdge(source="a", target="b")]))
    llm = FakeLLM([{"content": "曾经失败"}, {"content": "纠正成功"}, {"content": "已修复"}])
    engine = Compression(store, llm)
    body = Selection(canvas_id=canvas["id"], output_id="b", purpose="context")
    before = store.conn.total_changes
    plan = engine.prepare(body)
    assert "未连接" not in plan["text"] and plan["calls"] == 3
    assert engine.execute(Execution(**body.model_dump(), fingerprint=plan["fingerprint"]))["content"] == "已修复"
    assert "曾经失败" in llm.calls[-1]["user"] and "纠正成功" in llm.calls[-1]["user"]
    assert store.conn.total_changes == before


def test_unattributed_source_blocked_on_project_canvas_and_association(tmp_path):
    store, _src, p1, _p2, _s1, _s2, s_unattr = _seed_projects(tmp_path)
    t1 = store.create_task(Task(title="项目任务", objective="目标", project_id=p1))

    app = create_app(store, auth_enabled=False)
    client = TestClient(app)

    created = client.post(
        "/api/v1/canvases",
        json={
            "title": "未归属草稿",
            "graph": {
                "nodes": [
                    {"id": "s1", "type": "session", "data": {"session_id": s_unattr, "mode": "snapshot"}},
                    {"id": "out", "type": "context", "data": {"title": "输出"}},
                ],
                "edges": [{"id": "e1", "source": "s1", "target": "out", "type": "include"}],
            },
        },
    )
    assert created.status_code == 201
    cid = created.json()["id"]

    # Associating draft containing unattributed session with a project task must fail with INVALID_REFS_ON_ASSOCIATION
    assoc_fail = client.patch(
        f"/api/v1/canvases/{cid}/association",
        json={"base_revision": 1, "task_id": t1},
    )
    assert assoc_fail.status_code == 409
    assert assoc_fail.json()["detail"]["code"] == "INVALID_REFS_ON_ASSOCIATION"

    # Removing invalid refs allows association cleanly
    assoc_ok = client.patch(
        f"/api/v1/canvases/{cid}/association",
        json={"base_revision": 1, "task_id": t1, "remove_invalid_refs": True},
    )
    assert assoc_ok.status_code == 200
    assert assoc_ok.json()["removed_node_ids"] == ["s1"]

    # Directly saving an unattributed session onto a project canvas is rejected
    rev = assoc_ok.json()["canvas"]["current_revision"]
    save_fail = client.put(
        f"/api/v1/canvases/{cid}",
        json={
            "base_revision": rev,
            "nodes": [
                {"id": "s1", "type": "session", "data": {"session_id": s_unattr, "mode": "snapshot"}},
                {"id": "out", "type": "context", "data": {"title": "输出"}},
            ],
            "edges": [{"id": "e1", "source": "s1", "target": "out", "type": "include"}],
        },
    )
    assert save_fail.status_code == 422


def test_canvas_note_sanitized_in_memory_manifest_and_retry_conflict(tmp_path):
    store, _src, p1, _p2, s1, _s2, _s_unattr = _seed_projects(tmp_path)
    store.insert_events(s1, [
        AgentEvent(
            source="pi",
            source_session_id="s1",
            session_id=s1,
            sequence_no=1,
            type="user.message",
            actor="human",
            timestamp=datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
            content_text="决定采用 SQLite 存储",
        )
    ])

    app = create_app(store, auth_enabled=False)
    client = TestClient(app)
    secret = "sk-proj-1234567890abcdefghijklmnop"
    created = client.post(
        "/api/v1/canvases",
        json={
            "title": "含密钥备注画布",
            "project_id": p1,
            "graph": {
                "nodes": [
                    {"id": "s1", "type": "session", "data": {"session_id": s1, "mode": "snapshot"}},
                    {"id": "n1", "type": "note", "data": {"text": f"必须保留配置，不要泄露 {secret}"}},
                    {"id": "out", "type": "context", "data": {"title": "输出"}},
                ],
                "edges": [
                    {"id": "e1", "source": "s1", "target": "out", "type": "include"},
                    {"id": "e2", "source": "n1", "target": "out", "type": "include"},
                ],
            },
        },
    )
    assert created.status_code == 201
    cid = created.json()["id"]

    est = client.post(
        "/api/v1/memory-runs/estimate",
        json={"canvas_id": cid, "canvas_revision": 1, "output_node_id": "out", "mode": "local"},
    )
    assert est.status_code == 200
    assert secret not in str(est.json())

    run = client.post(
        "/api/v1/memory-runs",
        json={"canvas_id": cid, "canvas_revision": 1, "output_node_id": "out", "mode": "local", "persist": True},
    )
    assert run.status_code in (200, 202)
    run_id = run.json()["id"]

    saved = client.put(
        f"/api/v1/canvases/{cid}",
        json={
            "base_revision": 1,
            "title": "修订后画布",
            "nodes": created.json()["graph"]["nodes"],
            "edges": created.json()["graph"]["edges"],
        },
    )
    assert saved.status_code == 200

    retry = client.post(f"/api/v1/memory-runs/{run_id}/retry")
    assert retry.status_code == 409
    assert "REVISION_CONFLICT" in str(retry.json())


def test_tag_lifecycle_hooks_on_task_and_memory_updates(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    p1 = store.upsert_project("/tmp/proj-tag-life", "proj-tag-life")
    app = create_app(store, auth_enabled=False)
    client = TestClient(app)

    t1 = client.post("/api/v1/tasks", json={"title": "数据库迁移排查", "objective": "修复外键错误", "project_id": p1}).json()
    t2 = client.post("/api/v1/tasks", json={"title": "临时子任务", "objective": "合并后清理", "project_id": p1}).json()

    found = client.get("/api/v1/search/objects", params={"q": "外键错误", "project_id": p1}).json()
    assert any(item["object_id"] == t1["id"] for item in found["items"])

    tag = client.post("/api/v1/tags", json={"dimension": "purpose", "display_name": "排查故障", "scope": "project", "scope_id": p1}).json()
    with store._lock, store._write_tx():
        store.conn.execute(
            """INSERT INTO tag_bindings(id,object_type,object_id,object_version,tag_id,source,status,created_at,updated_at)
               VALUES ('tb-model-1','task',?,'v0',?,'model','confirmed','2026-01-01','2026-01-01')""",
            (t1["id"], tag["id"]),
        )
        store.conn.execute(
            """INSERT INTO tag_bindings(id,object_type,object_id,object_version,tag_id,source,status,created_at,updated_at)
               VALUES ('tb-merge-src','task',?,'v0',?,'manual','confirmed','2026-01-01','2026-01-01')""",
            (t2["id"], tag["id"]),
        )

    upd = client.patch(f"/api/v1/tasks/{t1['id']}", json={"title": "全新标题：权限改造"})
    assert upd.status_code == 200
    with store._lock:
        b_row = store.conn.execute("SELECT status FROM tag_bindings WHERE id='tb-model-1'").fetchone()
    assert b_row["status"] == "needs_review"

    merged = client.post(f"/api/v1/tasks/{t1['id']}/merge", json={"source_task_ids": [t2["id"]]})
    assert merged.status_code == 200
    with store._lock:
        gone = store.conn.execute("SELECT * FROM tag_bindings WHERE object_id=?", (t2["id"],)).fetchall()
    assert gone == []
