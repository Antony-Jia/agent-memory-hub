from fastapi.testclient import TestClient

from services.core.api.main import create_app
from services.core.database.store import SQLiteStore


def test_local_api_requires_token(tmp_path, monkeypatch):
    monkeypatch.setenv("AMH_API_TOKEN", "test-token")
    store = SQLiteStore(tmp_path / "amh.db")
    client = TestClient(create_app(store, auth_enabled=True))
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/dashboard").status_code == 401
    assert client.get("/api/v1/dashboard", headers={"x-amh-token": "test-token"}).status_code == 200
    store.close()
