from __future__ import annotations

import copy
import re
from typing import Any

SECRET_PATTERNS = [
    re.compile(r"(?i)(api[_-]?key|apikey|access[_-]?token|auth[_-]?token|bearer|password|passwd|secret)(\s*['\"]?\s*[:=]\s*['\"]?)[^\s'\",}]+"),
    re.compile(r"sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"ghp_[A-Za-z0-9_]{12,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{12,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
]

SENSITIVE_KEYS = {"api_key", "apikey", "token", "access_token", "authorization", "password", "secret", "bearer"}


def sanitize_text(text: str) -> str:
    result = text
    for pattern in SECRET_PATTERNS:
        result = pattern.sub(lambda match: (match.group(1) + match.group(2) + "[REDACTED]") if match.lastindex and match.lastindex >= 2 else "[REDACTED]", result)
    return result


def sanitize_value(value: Any) -> Any:
    if isinstance(value, dict):
        output = {}
        for key, item in value.items():
            if str(key).lower() in SENSITIVE_KEYS:
                output[key] = "[REDACTED]"
            else:
                output[key] = sanitize_value(item)
        return output
    if isinstance(value, list):
        return [sanitize_value(item) for item in value]
    if isinstance(value, str):
        return sanitize_text(value)
    return copy.deepcopy(value)
