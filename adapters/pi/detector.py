from pathlib import Path

from packages.contracts.sessions import AgentSource


def default_pi_sessions_root() -> Path:
    return Path.home() / ".pi" / "agent" / "sessions"


def detect_pi(root: str | Path | None = None) -> list[AgentSource]:
    root_path = Path(root).expanduser() if root else default_pi_sessions_root()
    if not root_path.exists():
        return []
    return [
        AgentSource(
            provider="pi",
            surface="cli",
            display_name="Pi",
            root_path=str(root_path),
            status="discovered",
        )
    ]
