from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path


def run(command: list[str], timeout: int = 4) -> dict[str, object]:
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        return {"ok": result.returncode == 0, "stdout": result.stdout[-2000:], "stderr": result.stderr[-2000:]}
    except FileNotFoundError:
        return {"ok": False, "stderr": f"not found: {command[0]}"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "stderr": "timeout"}


def exists(path: Path) -> dict[str, object]:
    return {"exists": path.exists(), "path": str(path)}


def main() -> int:
    home = Path.home()
    codex_home = Path(os.environ.get("CODEX_HOME", home / ".codex")).expanduser()
    report = {
        "pi": {"sessions": exists(home / ".pi" / "agent" / "sessions")},
        "codex": {
            "codex_home": str(codex_home),
            "sessions": exists(codex_home / "sessions"),
            "archived_sessions": exists(codex_home / "archived_sessions"),
            "executable": shutil.which("codex"),
            "app_server_help": run(["codex", "app-server", "--help"]) if shutil.which("codex") else {"ok": False},
        },
        "antigravity": {
            "executable": shutil.which("agy"),
            "version": run(["agy", "--version"]) if shutil.which("agy") else {"ok": False},
            "conversations_list": run(["agy", "conversations", "list", "--limit", "5"], timeout=8) if shutil.which("agy") else {"ok": False},
            "app": exists(home / ".gemini" / "antigravity"),
            "ide": exists(home / ".gemini" / "antigravity-ide"),
            "cli": exists(home / ".gemini" / "antigravity-cli"),
            "hooks_config": exists(home / ".gemini" / "config" / "hooks.json"),
        },
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
