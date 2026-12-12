from pathlib import Path
from typing import Any

from adapters.base.adapter import Adapter
from packages.contracts.events import AgentEvent, EventType
from packages.contracts.sessions import AgentSource

from .detector import detect_pi
from .parser import PiParser


class PiAdapter(Adapter):
    provider = "pi"
    surface = "cli"
    parser_version = PiParser.parser_version

    def __init__(self):
        self.parser = PiParser()

    def detect(self) -> list[AgentSource]:
        return detect_pi()

    def iter_session_files(self, root: str | Path) -> list[Path]:
        root_path = Path(root).expanduser()
        if not root_path.exists():
            return []
        return sorted(path for path in root_path.rglob("*.jsonl") if path.is_file())

    def normalize(self, record: dict[str, Any], *, source_session_id: str, sequence: int, source_ref: str) -> list[AgentEvent]:
        return self.parser.normalize(
            record, source_session_id=source_session_id, sequence=sequence, source_ref=source_ref
        )

    def supported_event_types(self) -> list[str]:
        return [
            EventType.SESSION_START.value,
            EventType.SESSION_UPDATE.value,
            EventType.USER_MESSAGE.value,
            EventType.ASSISTANT_MESSAGE.value,
            EventType.TOOL_CALL.value,
            EventType.TOOL_RESULT.value,
            EventType.COMMAND_EXEC.value,
            EventType.FILE_READ.value,
            EventType.FILE_WRITE.value,
            EventType.FILE_DELETE.value,
            EventType.MCP_CALL.value,
            EventType.TOOL_ERROR.value,
            EventType.SKILL_LOAD.value,
            EventType.MODEL_CHANGE.value,
            EventType.CONTEXT_COMPACT.value,
            EventType.USAGE_RECORDED.value,
        ]
