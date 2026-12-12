import json

from packages.contracts.sessions import AgentSource
from services.core.collector.service import CollectorService
from services.core.database.store import SQLiteStore


def test_hook_transcript_path_registers_source(tmp_path):
    hooks = tmp_path / "hooks"
    transcripts = tmp_path / "transcripts"
    hooks.mkdir()
    transcripts.mkdir()
    transcript = transcripts / "conversation.jsonl"
    transcript.write_text("", encoding="utf-8")
    record = {
        "event": {
            "hookEventName": "SessionStart",
            "conversationId": "c1",
            "cwd": str(tmp_path),
            "transcriptPath": str(transcript),
        }
    }
    (hooks / "spool.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
    store = SQLiteStore(tmp_path / "amh.db")
    hook_source = store.upsert_source(AgentSource(provider="antigravity", display_name="Hooks", root_path=str(hooks)))
    CollectorService(store).sync_source(hook_source)
    transcript_sources = [source for source in store.list_sources() if source.get("surface") == "transcript"]
    assert transcript_sources
    assert transcript_sources[0]["root_path"] == str(transcripts)
    store.close()
