from __future__ import annotations

import json
import shutil
import subprocess
from typing import Any


def list_conversations(limit: int = 0, timeout: float = 8.0) -> list[dict[str, Any]]:
    """Read-only Antigravity CLI history discovery.

    Output shape differs between versions. JSON is parsed when available;
    otherwise non-empty lines are returned as opaque records for manual adapter
    verification rather than guessing a fixed table structure.
    """
    if not shutil.which("agy"):
        return []
    result = subprocess.run(
        ["agy", "conversations", "list", "--limit", str(limit)],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "agy conversations list failed")
    text = result.stdout.strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return [item if isinstance(item, dict) else {"value": item} for item in parsed]
        if isinstance(parsed, dict):
            for key in ("conversations", "items", "results"):
                if isinstance(parsed.get(key), list):
                    return [item if isinstance(item, dict) else {"value": item} for item in parsed[key]]
            return [parsed]
    except json.JSONDecodeError:
        pass
    return [{"raw": line} for line in text.splitlines() if line.strip()]
