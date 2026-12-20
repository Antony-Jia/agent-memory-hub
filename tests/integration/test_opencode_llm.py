from datetime import datetime, timezone

import httpx

from packages.contracts.events import AgentEvent
from packages.contracts.sessions import AgentSource, SessionInfo
from packages.contracts.tasks import Task
from services.core.context_engine.engine import ContextEngine
from services.core.database.store import SQLiteStore
from services.core.llm import OpenCodeClient, OpenCodeConfig, OpenCodeError


def seed_task(tmp_path):
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="pi", display_name="Pi", root_path="/tmp/pi"))
    project_id = store.upsert_project("/tmp/opencode-project", "opencode-project")
    store.set_setting("project_policies", {project_id: {"allow_remote": True}})
    session_id = store.upsert_session(SessionInfo(source_id=source_id, source_session_id="s1", title="实现 HR SQL Agent"))
    store.insert_events(
        session_id,
        [
            AgentEvent(
                source="pi",
                source_session_id="s1",
                timestamp=datetime(2026, 12, 9, tzinfo=timezone.utc),
                type="assistant.message",
                actor="assistant",
                payload={"content": "已完成数据库查询模块。还需要完成 SQL 枚举识别。决定采用 SQLite。"},
            )
        ],
    )
    task_id = store.create_task(Task(title="HR SQL Agent", objective="实现自然语言到 SQL", project_id=project_id))
    store.link_task_session(task_id, session_id)
    return store, task_id


def test_opencode_client_uses_lowercase_env_and_required_headers(monkeypatch):
    monkeypatch.setenv("opencode_api_key", "test-key")
    monkeypatch.setenv("opencode_url", "https://opencode.example/v1")
    monkeypatch.setenv("opencode_model", "test-model")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["authorization"] = request.headers.get("authorization")
        seen["session"] = request.headers.get("x-opencode-session")
        seen["user_agent"] = request.headers.get("user-agent")
        seen["url"] = str(request.url)
        seen["payload"] = request.read().decode("utf-8")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": '{"ok": true}'}}]},
        )

    config = OpenCodeConfig.from_env()
    assert config is not None
    client = OpenCodeClient(config, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert client.complete_json(system="s", user="u", session_id="amh-task-test") == {"ok": True}
    assert seen["authorization"] == "Bearer test-key"
    assert seen["session"] == "amh-task-test"
    assert seen["user_agent"] == "agent-memory-hub/0.5"
    assert seen["url"] == "https://opencode.example/v1/chat/completions"
    assert '"model":"test-model"' in seen["payload"].replace(" ", "")


class FakeLLM:
    config = type("Config", (), {"model": "fake-model"})()

    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.calls = []

    def complete_json(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.result


def test_context_engine_uses_opencode_sections(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    store, task_id = seed_task(tmp_path)
    llm = FakeLLM(
        {
            "completed": ["模型总结：数据库查询模块已完成"],
            "decisions": ["模型总结：采用 SQLite"],
            "constraints": [],
            "failed_attempts": [],
            "pending": ["模型总结：完成 SQL 枚举识别"],
            "recommended_next_action": "先实现并验证 SQL 枚举识别。",
        }
    )
    engine = ContextEngine(store, llm=llm, use_llm=True, load_llm_from_env=False)
    package = engine.build_package(task_id)
    assert package.completed == ["模型总结：数据库查询模块已完成"]
    assert package.pending == ["模型总结：完成 SQL 枚举识别"]
    assert package.recommended_next_action == "先实现并验证 SQL 枚举识别。"
    assert package.generation["extractor"] == "opencode"
    from services.core.llm.policy import scoped_llm_session_id

    task_row = store.get_task(task_id) or {}
    assert llm.calls[0]["session_id"] == scoped_llm_session_id(task_row.get("project_id"), f"task:{task_id}", "context")
    store.close()


def test_context_engine_falls_back_to_local_rules(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    store, task_id = seed_task(tmp_path)
    llm = FakeLLM(error=OpenCodeError("boom"))
    engine = ContextEngine(store, llm=llm, use_llm=True, load_llm_from_env=False)
    package = engine.build_package(task_id)
    assert any("数据库查询模块" in item for item in package.completed)
    assert any("SQL 枚举识别" in item for item in package.pending)
    assert package.generation["extractor"] == "local-rules"
    store.close()


def test_periodic_checkpoint_never_calls_llm(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    store, _ = seed_task(tmp_path)
    llm = FakeLLM({"completed": ["不应使用"], "recommended_next_action": "不应使用"})
    engine = ContextEngine(store, llm=llm, use_llm=True, load_llm_from_env=False)
    records = engine.create_periodic_checkpoints()
    assert len(records) == 1
    assert llm.calls == []
    assert records[0].content_json["generation"]["extractor"] == "local-rules"
    store.close()


def test_context_engine_drops_ungrounded_llm_claims(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_OPENCODE_ENABLED", "1")
    store, task_id = seed_task(tmp_path)
    llm = FakeLLM(
        {
            "completed": ["模型总结：数据库查询模块已完成"],
            "decisions": ["模型总结：采用 SQLite", "凭空编造：生产环境必须迁移到云端"],
            "constraints": [],
            "failed_attempts": [],
            "pending": ["模型总结：完成 SQL 枚举识别"],
            "recommended_next_action": "继续本地实现。",
        }
    )
    engine = ContextEngine(store, llm=llm, use_llm=True, load_llm_from_env=False)
    package = engine.build_package(task_id)
    assert "模型总结：采用 SQLite" in package.decisions
    assert not any("凭空编造" in item for item in package.decisions)
    assert package.generation.get("ungrounded_items_dropped", 0) >= 1
    decision_claims = [claim for claim in package.claims if claim["type"] == "decision"]
    assert decision_claims and decision_claims[0]["evidence"][0]["event_id"]
    store.close()
