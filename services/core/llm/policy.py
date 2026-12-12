from __future__ import annotations

import os
from typing import Any, Iterable

from services.core.database.store import SQLiteStore


def remote_globally_enabled() -> bool:
    raw = os.environ.get("AMH_OPENCODE_ENABLED")
    if raw is None:
        return True
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def project_remote_allowed(store: SQLiteStore, project_id: str | None) -> bool:
    policies = store.get_setting("project_policies", {}) or {}
    policy = policies.get(project_id, {}) if isinstance(policies, dict) else {}
    return bool(policy.get("allow_remote"))


def remote_denial(
    store: SQLiteStore,
    task: dict[str, Any],
    *,
    instance_allowed: bool | None = None,
    source_project_ids: Iterable[str | None] = (),
) -> str | None:
    """Return a REMOTE_DISABLED reason when remote processing must not run.

    Remote processing requires every layer to opt in: the global switch, the
    project policy, an optional MCP instance policy, and source ownership that
    stays inside the task project. ``None`` source project ids are treated as
    unattributed legacy data and do not by themselves grant or deny access.
    """
    if not remote_globally_enabled():
        return "REMOTE_DISABLED: remote processing is disabled globally"
    if instance_allowed is False:
        return "REMOTE_DISABLED: remote processing is not allowed for this MCP instance"
    if not project_remote_allowed(store, task.get("project_id")):
        return "REMOTE_DISABLED: remote processing is not allowed for this project"
    task_project = task.get("project_id")
    for project_id in source_project_ids:
        if project_id and project_id != task_project:
            return "REMOTE_DISABLED: sources outside the task project cannot be sent for remote processing"
    return None
