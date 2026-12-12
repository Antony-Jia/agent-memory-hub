from __future__ import annotations

import subprocess
from pathlib import Path


def _git(args: list[str], cwd: Path) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args], cwd=cwd, text=True, capture_output=True, timeout=2, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def identify_project(cwd: str | None) -> dict[str, str | None] | None:
    if not cwd:
        return None
    path = Path(cwd).expanduser()
    if not path.exists():
        return {"canonical_root": str(path), "name": path.name, "git_remote": None, "git_branch": None}
    root_text = _git(["rev-parse", "--show-toplevel"], path)
    root = Path(root_text).resolve() if root_text else path.resolve()
    remote = _git(["config", "--get", "remote.origin.url"], root) if root_text else None
    branch = _git(["branch", "--show-current"], root) if root_text else None
    return {
        "canonical_root": str(root),
        "name": root.name,
        "git_remote": remote,
        "git_branch": branch,
    }
