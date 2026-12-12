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
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s-long"))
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
    task_id = store.create_task(Task(title="压缩", objective="验证预算压缩"))
    store.link_task_session(task_id, session_id)
    return store, task_id


def test_budget_compression_is_explicit_and_never_exceeds_final_render(tmp_path):
    store, task_id = seed_long_progress(tmp_path)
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


def test_llm_compression_is_validated_and_falls_back_to_local(tmp_path):
    class FakeLLM:
        config = type("Config", (), {"model": "fake-compressor"})()

        def __init__(self, compressed):
            self.compressed = compressed
            self.calls = []

        def complete_json(self, **kwargs):
            self.calls.append(kwargs)
            return {"compressed": self.compressed}

    store, task_id = seed_long_progress(tmp_path)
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
