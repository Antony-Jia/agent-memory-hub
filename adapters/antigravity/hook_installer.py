from __future__ import annotations

import json
import shlex
import shutil
from pathlib import Path
from typing import Any


def amh_hook_config(command_path: str) -> dict[str, Any]:
    command_path = shlex.quote(command_path)
    return {
        "amh-collector": {
            "SessionStart": [
                {"type": "command", "command": f"{command_path} session-start", "timeout": 2}
            ],
            "PostToolUse": [
                {
                    "matcher": "*",
                    "hooks": [
                        {"type": "command", "command": f"{command_path} post-tool-use", "timeout": 2}
                    ],
                }
            ],
            "PostInvocation": [
                {"type": "command", "command": f"{command_path} post-invocation", "timeout": 2}
            ],
        }
    }


def merge_hooks(existing: dict[str, Any], command_path: str) -> dict[str, Any]:
    """Merge AMH hook settings without overwriting user-owned hook entries."""
    merged = dict(existing or {})
    ours = amh_hook_config(command_path)["amh-collector"]
    target = dict(merged.get("amh-collector") or {})
    for event_name, entries in ours.items():
        current = target.setdefault(event_name, [])
        if not isinstance(current, list):
            # Preserve an unexpected user value under a namespaced backup key rather than overwriting it.
            target[f"_amh_original_{event_name}"] = current
            current = []
            target[event_name] = current
        for entry in entries:
            if entry not in current:
                current.append(entry)
    merged["amh-collector"] = target
    return merged


def install_hooks(config_path: str | Path, command_path: str, *, backup: bool = True) -> Path:
    path = Path(config_path).expanduser()
    existing: dict[str, Any] = {}
    if path.exists():
        if backup:
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except json.JSONDecodeError:
            existing = {}
    merged = merge_hooks(existing, command_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(merged, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path
