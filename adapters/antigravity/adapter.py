from pathlib import Path
from typing import Any

from adapters.base.adapter import Adapter
from packages.contracts.events import AgentEvent, EventType
from packages.contracts.sessions import AgentSource

from .detector import detect_antigravity
from .parser import AntigravityTranscriptParser


class AntigravityAdapter(Adapter):
    provider = "antigravity"
    surface = "desktop"
    parser_version = AntigravityTranscriptParser.parser_version

    def __init__(self):
        self.parser = AntigravityTranscriptParser()

    def detect(self) -> list[AgentSource]:
        return detect_antigravity()

    def iter_session_files(self, root: str | Path) -> list[Path]:
        root_path = Path(root).expanduser()
        if root_path.is_file():
            return [root_path]
        if not root_path.exists():
            return []
        files = sorted(
            path
            for path in root_path.rglob("*.jsonl")
            if path.is_file() and "chunks" not in path.parts
        )
        full_transcripts = {path.parent for path in files if path.name == "transcript_full.jsonl"}
        return [
            path
            for path in files
            if not (path.name == "transcript.jsonl" and path.parent in full_transcripts)
        ]

    def normalize(self, record: dict[str, Any], *, source_session_id: str, sequence: int, source_ref: str) -> list[AgentEvent]:
        return self.parser.normalize(
            record, source_session_id=source_session_id, sequence=sequence, source_ref=source_ref
        )

    def supported_event_types(self) -> list[str]:
        return [
            EventType.SESSION_START.value,
            EventType.USER_MESSAGE.value,
            EventType.ASSISTANT_MESSAGE.value,
            EventType.TOOL_CALL.value,
            EventType.TOOL_RESULT.value,
            EventType.TOOL_ERROR.value,
            EventType.USAGE_RECORDED.value,
        ]
