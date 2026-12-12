from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class JSONLReadResult:
    records: list[dict[str, Any]] = field(default_factory=list)
    errors: list[tuple[int, str, str]] = field(default_factory=list)
    offset: int = 0
    file_size: int = 0
    truncated: bool = False
    line_count: int = 0
    line_numbers: list[int] = field(default_factory=list)


def read_jsonl_increment(path: str | Path, offset: int = 0) -> JSONLReadResult:
    """Read complete JSONL lines from offset without consuming a partial final line."""
    file_path = Path(path)
    result = JSONLReadResult(offset=offset)
    try:
        size = file_path.stat().st_size
    except FileNotFoundError:
        return result
    result.file_size = size
    if offset > size:
        offset = 0
        result.truncated = True
    with file_path.open("rb") as handle:
        handle.seek(offset)
        data = handle.read()
    if not data:
        result.offset = offset
        return result
    complete_end = data.rfind(b"\n") + 1
    if complete_end == 0:
        result.offset = offset
        return result
    complete = data[:complete_end]
    result.offset = offset + complete_end
    lines = complete.splitlines()
    result.line_count = len(lines)
    for index, raw_line in enumerate(lines, start=1):
        if not raw_line.strip():
            continue
        try:
            value = json.loads(raw_line.decode("utf-8"))
            if isinstance(value, dict):
                result.records.append(value)
                result.line_numbers.append(index)
            else:
                result.errors.append((index, "JSONL row is not an object", raw_line[:500].decode("utf-8", "replace")))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            result.errors.append((index, str(exc), raw_line[:500].decode("utf-8", "replace")))
    return result


def file_identity(path: str | Path) -> str | None:
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return f"{stat.st_dev}:{stat.st_ino}"
