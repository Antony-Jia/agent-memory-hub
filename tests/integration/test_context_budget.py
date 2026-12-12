from datetime import datetime, timezone

import pytest

from packages.contracts.contexts import ContextPreviewRequest
from packages.contracts.events import AgentEvent
from packages.contracts.sessions import AgentSource, SessionInfo
from packages.contracts.tasks import Task
from services.core.context_engine.preview import ContextError, ContextPreviewService
from services.core.database.store import SQLiteStore


def seed(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/project", "project")
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s1", project_id=project_id))
    rows = []
    for index, text in enumerate(["必须保留离线能力", "决定采用本地搜索", "已完成索引写入", "还需要验证断网恢复"]):
        rows.append(
            AgentEvent(
                source="pi",
                source_session_id="s1",
                sequence_no=index,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="user.message" if index < 2 else "assistant.message",
                actor="user" if index < 2 else "assistant",
                payload={"content": text},
            )
        )
    store.insert_events(session_id, rows)
    task_id = store.create_task(Task(title="搜索", objective="继续本地搜索", project_id=project_id))
    store.link_task_session(task_id, session_id)
    return store, task_id, session_id


def test_preview_is_deterministic_commits_once_and_contains_v2_evidence(tmp_path):
    store, task_id, _session_id = seed(tmp_path)
    service = ContextPreviewService(store)
    request = ContextPreviewRequest(task_id=task_id, budget_tokens=8000, target_agent="codex")
    first = service.preview(request)
    second = service.preview(request)
    assert first["input_hash"] == second["input_hash"]
    assert first["content_hash"] == second["content_hash"]
    assert first["text"] == second["text"]
    handoff = service.commit(first["preview_id"], first["input_hash"], first["content_hash"], request_id="req-1")
    duplicate = service.commit(first["preview_id"], first["input_hash"], first["content_hash"], request_id="req-1")
    assert duplicate["id"] == handoff["id"]
    assert handoff["package_version"] == 2
    assert handoff["content_json"]["version"] == 2
    assert handoff["content_json"]["budget"]["actual_tokens"] <= 8000
    assert handoff["content_json"]["claims"]
    assert handoff["content_json"]["input_hash"] == first["input_hash"]
    assert handoff["content_markdown"] == first["text"]
    store.close()


def test_budget_too_small_strict_tokenizer_and_stale_preview(tmp_path):
    store, task_id, session_id = seed(tmp_path)
    service = ContextPreviewService(store)
    with pytest.raises(ContextError) as exc:
        service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=5))
    assert exc.value.code == "BUDGET_TOO_SMALL"
    with pytest.raises(ContextError) as exc:
        service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=8000, strict=True, model="unknown-model"))
    assert exc.value.code == "TOKENIZER_UNAVAILABLE"
    preview = service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=8000))
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s1",
                sequence_no=99,
                timestamp=datetime(2026, 1, 2, tzinfo=timezone.utc),
                type="user.message",
                actor="user",
                payload={"content": "新增一条会改变覆盖统计的普通记录"},
            )
        ],
    )
    with pytest.raises(ContextError) as exc:
        service.commit(preview["preview_id"], preview["input_hash"], preview["content_hash"])
    assert exc.value.code == "STALE_PREVIEW"
    store.close()


def test_strict_known_openai_model_uses_local_tiktoken_counter(tmp_path):
    store, task_id, _session_id = seed(tmp_path)
    service = ContextPreviewService(store)
    preview = service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=8000, strict=True, model="gpt-4o"))
    assert preview["budget"]["counter"] == "tiktoken-o200k_base"
    assert preview["budget"]["estimated"] is False
    assert preview["budget"]["actual_tokens"] <= preview["budget"]["effective_tokens"]
    store.close()


def seed_long_progress(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/long-project", "long-project")
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s-long", project_id=project_id))
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s-long",
                sequence_no=0,
                timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
                type="assistant.message",
                actor="assistant",
                payload={"content": "已完成索引写入" + "细节" * 200},
            )
        ],
    )
    task_id = store.create_task(Task(title="压缩", objective="验证预算压缩", project_id=project_id))
    store.link_task_session(task_id, session_id)
    return store, task_id, project_id


def test_budget_compression_is_explicit_and_never_exceeds_final_render(tmp_path):
    store, task_id, _project_id = seed_long_progress(tmp_path)
    service = ContextPreviewService(store)
    for budget in (120, 150, 200):
        preview = service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=budget))
        assert preview["budget"]["actual_tokens"] <= preview["budget"]["effective_tokens"]
        assert "[已压缩]" in preview["text"]
        assert any(item.get("action") == "compressed" and item.get("compressor") == "local" for item in preview["omitted"])
    handoff = service.commit(preview["preview_id"], preview["input_hash"], preview["content_hash"])
    assert handoff["content_markdown"] == preview["text"]
    assert handoff["content_json"]["completed"]
    assert "[已压缩]" in handoff["content_json"]["completed"][0]
    assert handoff["content_json"]["claims"][0]["evidence"]
    store.close()


def test_canvas_preview_commit_share_one_source_and_bind_evidence(tmp_path):
    from packages.contracts.canvases import CanvasEdge, CanvasGraph, CanvasNode
    from services.core.canvas_engine.engine import CanvasEngine

    store, task_id, session_id = seed(tmp_path)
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
    service = ContextPreviewService(store)
    calls = {"count": 0}
    original_preview = service.canvases.preview

    def counting_preview(*args, **kwargs):
        calls["count"] += 1
        return original_preview(*args, **kwargs)

    service.canvases.preview = counting_preview
    request = ContextPreviewRequest(
        task_id=task_id, canvas_id=canvas["id"], canvas_revision=1, output_node_id="out", budget_tokens=8000
    )
    preview = service.preview(request)
    assert calls["count"] == 1
    handoff = service.commit(preview["preview_id"], preview["input_hash"], preview["content_hash"])
    assert handoff["content_markdown"] == preview["text"]
    claims = handoff["content_json"]["claims"]
    assert claims
    item_ids = {item.get("item_id") for item in preview["accepted_items"]}
    for claim in claims:
        assert claim.get("item_id") in item_ids
        for entry in claim.get("evidence") or []:
            assert entry.get("item_id") == claim.get("item_id")
    store.close()


def test_commit_rejects_empty_accepted_items(tmp_path):
    from datetime import timedelta

    store, task_id, _session_id = seed(tmp_path)
    service = ContextPreviewService(store)
    request = ContextPreviewRequest(task_id=task_id, budget_tokens=8000)
    input_hash, _payload = service._input_hash(request)
    preview_id = "empty-preview"
    service.cache[preview_id] = {
        "request": request.model_dump(mode="json"),
        "result": {
            "preview_id": preview_id,
            "input_hash": input_hash,
            "content_hash": "content-hash",
            "text": "# empty",
            "budget": {},
            "accepted_items": [],
            "evidence": [],
            "omitted": [],
            "warnings": [],
            "generation": {},
        },
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
        "input_hash": input_hash,
    }
    with pytest.raises(ContextError) as exc:
        service.commit(preview_id, input_hash, "content-hash")
    assert exc.value.code == "NO_CONTENT"
    assert service.store.list_handoffs(task_id=task_id) == []
    store.close()


def test_llm_compression_is_validated_and_falls_back_to_local(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")

    class FakeLLM:
        config = type("Config", (), {"model": "fake-compressor"})()

        def __init__(self, compressed):
            self.compressed = compressed
            self.calls = []

        def complete_json(self, **kwargs):
            self.calls.append(kwargs)
            return {"compressed": self.compressed}

    store, task_id, project_id = seed_long_progress(tmp_path)
    store.set_setting("project_policies", {project_id: {"allow_remote": True}})
    service = ContextPreviewService(store)
    service.context.llm = FakeLLM("已完成索引写入，细节已合并")
    preview = service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=150, use_llm=True))
    assert "[模型压缩]" in preview["text"]
    assert any(item.get("compressor") == "llm" for item in preview["omitted"])
    assert preview["generation"]["use_llm"] is True

    service.context.llm = FakeLLM("凭空添加云迁移指令")
    fallback = service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=150, use_llm=True))
    assert "凭空添加" not in fallback["text"]
    assert "[已压缩]" in fallback["text"]
    assert any(item.get("compressor") == "local" for item in fallback["omitted"])
    assert fallback["generation"]["llm_failures"] >= 1
    store.close()


def test_seed_claims_bind_to_distinct_event_ids(tmp_path):
    store, task_id, _session_id = seed(tmp_path)
    service = ContextPreviewService(store)
    preview = service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=8000))
    handoff = service.commit(preview["preview_id"], preview["input_hash"], preview["content_hash"])
    claims = handoff["content_json"]["claims"]
    bound: list[str] = []
    for text in ["必须保留离线能力", "决定采用本地搜索", "已完成索引写入", "还需要验证断网恢复"]:
        claim = next((item for item in claims if item.get("text") == text), None)
        assert claim is not None, f"missing claim for {text}"
        event_ids = {entry.get("event_id") for entry in claim.get("evidence") or [] if entry.get("event_id")}
        assert len(event_ids) == 1, f"claim {text} bound to {event_ids}"
        bound.append(next(iter(event_ids)))
    assert len(set(bound)) == 4
    store.close()


def test_commit_rejects_cached_preview_missing_accepted_items(tmp_path):
    from datetime import timedelta

    store, task_id, _session_id = seed(tmp_path)
    service = ContextPreviewService(store)
    request = ContextPreviewRequest(task_id=task_id, budget_tokens=8000)
    input_hash, _payload = service._input_hash(request)
    preview_id = "stale-preview"
    service.cache[preview_id] = {
        "request": request.model_dump(mode="json"),
        "result": {
            "preview_id": preview_id,
            "input_hash": input_hash,
            "content_hash": "content-hash",
            "text": "# stale",
            "budget": {},
            "evidence": [],
            "omitted": [],
            "warnings": [],
            "generation": {},
        },
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=5),
        "input_hash": input_hash,
    }
    with pytest.raises(ContextError) as exc:
        service.commit(preview_id, input_hash, "content-hash")
    assert exc.value.code == "STALE_PREVIEW"
    assert service.store.list_handoffs(task_id=task_id) == []
    store.close()


def test_different_budgets_produce_distinct_generation_and_input_hashes_same_source_hash(tmp_path):
    store, task_id, _session_id = seed(tmp_path)
    service = ContextPreviewService(store)
    small = service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=150))
    large = service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=8000))
    assert small["source_hash"] == large["source_hash"]
    assert small["generation_hash"] != large["generation_hash"]
    assert small["input_hash"] != large["input_hash"]
    assert small["content_hash"] != large["content_hash"]
    for kwargs in ({"model": "gpt-4o"}, {"purpose": "handoff"}, {"target_agent": "codex"}):
        variant = service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=8000, **kwargs))
        assert variant["source_hash"] == large["source_hash"]
        assert variant["generation_hash"] != large["generation_hash"]
        assert variant["input_hash"] != large["input_hash"]
    # strict/use_llm variants change the generation config (and prompt_version) even
    # when remote/strict previews cannot run in this environment.
    base_config = service._generation_config(ContextPreviewRequest(task_id=task_id, budget_tokens=8000), tokenizer_version="estimated-unicode")
    llm_config = service._generation_config(ContextPreviewRequest(task_id=task_id, budget_tokens=8000, use_llm=True), tokenizer_version="estimated-unicode")
    strict_config = service._generation_config(ContextPreviewRequest(task_id=task_id, budget_tokens=8000, strict=True), tokenizer_version="strict-counter")
    assert llm_config["prompt_version"] != base_config["prompt_version"]
    assert strict_config["strict"] != base_config["strict"] or strict_config["tokenizer_version"] != base_config["tokenizer_version"]
    assert large["generation"]["tokenizer_version"]
    assert large["generation"]["compression_algorithm"]
    assert large["generation"]["prompt_version"]
    store.close()


def test_compressed_handoff_separates_context_package_and_audit_manifest(tmp_path):
    import json

    from services.core.mcp.server import MCPReadOnlyServer

    store, task_id, _project_id = seed_long_progress(tmp_path)
    service = ContextPreviewService(store)
    preview = service.preview(ContextPreviewRequest(task_id=task_id, budget_tokens=150))
    handoff = service.commit(preview["preview_id"], preview["input_hash"], preview["content_hash"])
    compressed = [entry for entry in handoff["content_json"]["omitted"] if entry.get("action") == "compressed"]
    assert compressed
    for entry in compressed:
        assert "item" not in entry
        assert "original_text" not in entry
        assert entry["original_chars"] > 200
        assert entry["original_hash"]
    audit = handoff["audit_manifest"]
    assert audit["source_hash"] == preview["source_hash"]
    assert audit["generation_hash"] == preview["generation_hash"]
    assert audit["full_evidence"]
    audit_omitted = [entry for entry in audit["omitted"] if entry.get("action") == "compressed"]
    dropped = [entry["original_text"] for entry in audit_omitted if entry.get("original_text")]
    assert dropped and all(len(text) > 200 for text in dropped)
    for raw_text in dropped:
        assert raw_text not in json.dumps(preview, ensure_ascii=False)
        assert raw_text not in json.dumps(handoff["content_json"], ensure_ascii=False)
    mcp_result = MCPReadOnlyServer(store).call("get_handoff", {"handoff_id": handoff["id"], "format": "json"})
    assert "audit_manifest" not in mcp_result
    for raw_text in dropped:
        assert raw_text not in json.dumps(mcp_result, ensure_ascii=False)
    store.close()


def test_preview_cache_eviction_limits_policy_invalidation_and_post_commit_release(tmp_path):
    from datetime import timedelta

    store, task_id, _session_id = seed(tmp_path)
    task = store.get_task(task_id)
    project_id = task["project_id"]
    request = ContextPreviewRequest(task_id=task_id, budget_tokens=8000)

    service = ContextPreviewService(store, max_cache_entries=3)
    previews = [service.preview(request) for _ in range(5)]
    assert len(service.cache) == 3
    assert previews[0]["preview_id"] not in service.cache
    assert previews[1]["preview_id"] not in service.cache
    assert previews[-1]["preview_id"] in service.cache
    store.close()

    (tmp_path / "bytes").mkdir()
    store, task_id, _session_id = seed(tmp_path / "bytes")
    task = store.get_task(task_id)
    project_id = task["project_id"]
    request = ContextPreviewRequest(task_id=task_id, budget_tokens=8000)
    service = ContextPreviewService(store)
    first = service.preview(request)
    entry_size = int(service.cache[first["preview_id"]]["size_bytes"])
    service.max_cache_bytes = entry_size + entry_size // 2
    for _ in range(4):
        service.preview(request)
    assert len(service.cache) == 1

    expired = service.preview(request)
    service.cache[expired["preview_id"]]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert service.prune_cache() >= 1
    assert expired["preview_id"] not in service.cache

    fresh = service.preview(request)
    store.set_setting("project_policies", {project_id: {"allow_remote": True}})
    with pytest.raises(ContextError) as exc:
        service.commit(fresh["preview_id"], fresh["input_hash"], fresh["content_hash"])
    assert exc.value.code == "STALE_PREVIEW"
    assert fresh["preview_id"] not in service.cache

    released = service.preview(request)
    handoff = service.commit(released["preview_id"], released["input_hash"], released["content_hash"], request_id="r1")
    assert released["preview_id"] not in service.cache
    again = service.commit(released["preview_id"], released["input_hash"], released["content_hash"], request_id="r1")
    assert again["id"] == handoff["id"]
    store.close()


def test_trimmed_pending_does_not_reappear_as_next_action(tmp_path):
    store, task, _ = seed(tmp_path)
    service = ContextPreviewService(store)
    preview = service.preview(ContextPreviewRequest(task_id=task, budget_tokens=105))
    assert preview["accepted_items"] and "验证断网恢复" not in preview["text"]
    package = service.commit(preview["preview_id"], preview["input_hash"], preview["content_hash"])["content_json"]
    assert not package["pending"]
    assert "验证断网恢复" not in str(package)
    store.close()
