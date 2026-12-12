import sqlite3

from services.core.database.schema import SCHEMA_SQL, SCHEMA_VERSION
from services.core.database.store import SQLiteStore


def test_v1_database_upgrades_to_latest_with_backup_and_preserves_rows(tmp_path):
    path = tmp_path / "upgrade.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_SQL)
    conn.execute("INSERT INTO schema_migrations(version) VALUES (1)")
    conn.execute("INSERT INTO projects(id,name,canonical_root) VALUES ('p1','project','/tmp/project')")
    conn.execute("INSERT INTO tasks(id,title) VALUES ('t1','task')")
    conn.execute("INSERT INTO handoffs(id,task_id,content_json,content_markdown) VALUES ('h1','t1','{}','markdown')")
    conn.commit()
    conn.close()
    store = SQLiteStore(path)
    assert store.schema_version() == SCHEMA_VERSION
    handoff = store.get_handoff("h1")
    assert handoff["content_markdown"] == "markdown"
    assert handoff["kind"] == "legacy"
    assert handoff["save_seq"] == 1
    backups = list(tmp_path.glob("upgrade.db.backup-v1-*"))
    assert backups
    store.close()
    reopened = SQLiteStore(path)
    assert reopened.schema_version() == SCHEMA_VERSION
    assert not (tmp_path / "upgrade.db.migrate.lock").exists()
    reopened.close()


def test_newer_database_is_rejected(tmp_path):
    path = tmp_path / "newer.db"
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_SQL)
    conn.execute("INSERT INTO schema_migrations(version) VALUES (?)", (SCHEMA_VERSION + 1,))
    conn.commit()
    conn.close()
    try:
        SQLiteStore(path)
    except RuntimeError as exc:
        assert "newer" in str(exc)
    else:
        raise AssertionError("newer schema must be rejected")


def test_concurrent_initialization_uses_migration_lock_and_converges(tmp_path):
    import threading

    path = tmp_path / "concurrent.db"
    errors = []

    def open_store():
        try:
            store = SQLiteStore(path)
            assert store.schema_version() == SCHEMA_VERSION
            store.close()
        except Exception as exc:  # pragma: no cover - failure is asserted below
            errors.append(exc)

    threads = [threading.Thread(target=open_store) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    store = SQLiteStore(path)
    assert store.schema_version() == SCHEMA_VERSION
    store.close()
    assert not (tmp_path / "concurrent.db.migrate.lock").exists()
