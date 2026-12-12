import os
import shutil
from pathlib import Path

from packages.contracts.sessions import AgentSource

from .app_server import default_snapshot_dir


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).expanduser()


def detect_codex(root: str | Path | None = None) -> list[AgentSource]:
    home = Path(root).expanduser() if root else codex_home()
    sources: list[AgentSource] = []
    sessions = home / "sessions"
    archived = home / "archived_sessions"
    for path, surface, name in ((sessions, "cli", "Codex"), (archived, "cli", "Codex Archived")):
        if path.exists():
            sources.append(
                AgentSource(provider="codex", surface=surface, display_name=name, root_path=str(path), status="discovered")
            )
    snapshot = default_snapshot_dir()
    if shutil.which("codex") or snapshot.exists():
        sources.append(
            AgentSource(
                provider="codex",
                surface="app-server",
                display_name="Codex App Server",
                root_path=str(snapshot),
                status="discovered",
            )
        )
    return sources
