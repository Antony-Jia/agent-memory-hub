import json

from packages.contracts.sessions import AgentSource
from services.core.collector.service import CollectorService
from services.core.database.store import SQLiteStore


def test_antigravity_artifact_directory_is_indexed(tmp_path):
    artifact_dir = tmp_path / "artifacts"
    artifact_dir.mkdir()
    artifact = artifact_dir / "screenshot.png"
    artifact.write_bytes(b"png")
    record = {
        "hookEventName": "SessionStart",
        "conversationId": "conv-artifact",
        "cwd": str(tmp_path),
        "transcriptPath": str(tmp_path / "transcript.jsonl"),
        "artifactDirectoryPath": str(artifact_dir),
        "modelName": "gemini",
        "timestamp": "2026-12-09T12:00:00Z",
    }
    root = tmp_path / "hooks"
    root.mkdir()
    (root / "spool.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
    store = SQLiteStore(tmp_path / "amh.db")
    source_id = store.upsert_source(AgentSource(provider="antigravity", display_name="AG", root_path=str(root)))
    result = CollectorService(store).sync_source(source_id)
    assert result["inserted"] == 1
    artifacts = store.list_artifacts()
    assert len(artifacts) == 1
    assert artifacts[0]["path"] == str(artifact)
    assert artifacts[0]["sha256"]
    store.close()
