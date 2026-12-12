from __future__ import annotations

import json
import os

from services.core.collector.service import CollectorService
from services.core.database.store import SQLiteStore, default_db_path


def main() -> int:
    store = SQLiteStore(os.environ.get("AMH_DB", default_db_path()))
    try:
        result = CollectorService(store).sync_all()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
