from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def default_spool_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / "AgentMemoryHub" / "spool"


def write_spool(event: dict[str, Any], spool_dir: str | Path | None = None) -> Path:
    directory = Path(spool_dir).expanduser() if spool_dir else default_spool_dir()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, 0o700)
    except OSError:
        pass
    path = directory / "antigravity-hook-events.jsonl"
    envelope = {
        "received_at": datetime.now(timezone.utc).isoformat(),
        "event": event,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(envelope, ensure_ascii=False, separators=(",", ":")) + "\n")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="amh-hook")
    parser.add_argument("hook", nargs="?", default="unknown")
    parser.add_argument("--spool-dir", default=None)
    try:
        args = parser.parse_known_args(argv)[0]
    except SystemExit:
        args = argparse.Namespace(hook="unknown", spool_dir=None)
    try:
        raw = sys.stdin.read()
        event = json.loads(raw) if raw.strip() else {}
        if not isinstance(event, dict):
            event = {"raw": raw}
        hook_names = {"session-start": "SessionStart", "post-tool-use": "PostToolUse", "post-invocation": "PostInvocation"}
        event.setdefault("hookEventName", hook_names.get(args.hook, args.hook))
        write_spool(event, args.spool_dir)
    except Exception:
        # Hooks must never break the agent's execution, even if local collection fails.
        pass
    sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
