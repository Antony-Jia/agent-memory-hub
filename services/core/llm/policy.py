from __future__ import annotations

import hashlib
import os
from typing import Any, Iterable

from services.core.database.store import SQLiteStore


def remote_globally_enabled() -> bool:
    raw = os.environ.get("AMH_OPENCODE_ENABLED")
    if raw is None:
        return True
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def project_remote_allowed(store: SQLiteStore, project_id: str | None) -> bool:
    if not project_id:
        return False
    policies = store.get_setting("project_policies", {}) or {}
    policy = policies.get(project_id, {}) if isinstance(policies, dict) else {}
    return bool(policy.get("allow_remote"))


def scoped_llm_session_id(
    project_id: str | None,
    scope_id: str | None,
    purpose: str,
) -> str:
    """Build an isolated x-opencode-session identifier per project, scope, and purpose."""
    raw = f"{project_id or 'none'}:{scope_id or 'none'}:{purpose or 'default'}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    safe_purpose = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in (purpose or "default"))[:24]
    return f"amh-{safe_purpose}-{digest}"


def remote_denial_for_scope(
    store: SQLiteStore,
    project_id: str | None,
    *,
    instance_allowed: bool | None = None,
    source_project_ids: Iterable[str | None] = (),
    require_attributed_sources: bool = True,
) -> str | None:
    """Return a REMOTE_DISABLED reason when remote processing must not run.

    Remote processing requires every layer to opt in: the global switch, an
    explicit project_id, the project policy, an optional MCP instance policy,
    and source ownership that stays inside the resolved project.
    """
    if not remote_globally_enabled():
        return "REMOTE_DISABLED: remote processing is disabled globally"
    if instance_allowed is False:
        return "REMOTE_DISABLED: remote processing is not allowed for this MCP instance"
    if not project_id:
        return "REMOTE_DISABLED: remote processing is not allowed without a resolved project"
    if not project_remote_allowed(store, project_id):
        return "REMOTE_DISABLED: remote processing is not allowed for this project"
    for src_project_id in source_project_ids:
        if src_project_id is None:
            if require_attributed_sources:
                return "REMOTE_DISABLED: unattributed sources cannot be sent for remote processing"
            continue
        if src_project_id != project_id:
            return "REMOTE_DISABLED: sources outside the project cannot be sent for remote processing"
    return None


def remote_denial(
    store: SQLiteStore,
    task: dict[str, Any],
    *,
    instance_allowed: bool | None = None,
    source_project_ids: Iterable[str | None] = (),
    require_attributed_sources: bool = False,
) -> str | None:
    """Legacy task adapter over remote_denial_for_scope."""
    return remote_denial_for_scope(
        store,
        task.get("project_id"),
        instance_allowed=instance_allowed,
        source_project_ids=source_project_ids,
        require_attributed_sources=require_attributed_sources,
    )
