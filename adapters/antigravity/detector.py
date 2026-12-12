from pathlib import Path

from packages.contracts.sessions import AgentSource

SURFACE_DIRS = {
    "desktop": ".gemini/antigravity",
    "ide": ".gemini/antigravity-ide",
    "cli": ".gemini/antigravity-cli",
}


def detect_antigravity(home: str | Path | None = None) -> list[AgentSource]:
    base = Path(home).expanduser() if home else Path.home()
    sources: list[AgentSource] = []
    for surface, relative in SURFACE_DIRS.items():
        root = base / relative
        if root.exists():
            sources.append(
                AgentSource(
                    provider="antigravity",
                    surface=surface,
                    display_name=f"Antigravity {surface.upper()}",
                    root_path=str(root),
                    status="discovered",
                )
            )
    return sources
