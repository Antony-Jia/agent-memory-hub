from __future__ import annotations

from typing import Any


def build_branch_tree(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a source-event tree and mark the latest active branch.

    Pi sessions are trees rather than a linear list. Events store the original
    parent id in parent_event_id, so this function intentionally uses source ids
    rather than database UUIDs.
    """
    nodes: dict[str, dict[str, Any]] = {}
    children: dict[str, list[str]] = {}
    for event in events:
        key = event.get("source_event_id") or event["id"]
        nodes[key] = {
            "id": key,
            "event_id": event["id"],
            "type": event["event_type"],
            "actor": event["actor"],
            "timestamp": event["timestamp"],
            "sequence_no": event["sequence_no"],
            "parent_id": event.get("parent_event_id"),
            "children": [],
            "active": False,
        }
    for key, node in nodes.items():
        parent = node.get("parent_id")
        if parent in nodes:
            children.setdefault(parent, []).append(key)
    for parent, child_ids in children.items():
        child_ids.sort(key=lambda item: (nodes[item]["timestamp"], nodes[item]["sequence_no"]))
        nodes[parent]["children"] = child_ids
    child_set = {child for values in children.values() for child in values}
    roots = [key for key in nodes if key not in child_set or not nodes[key].get("parent_id")]
    leaves = [key for key in nodes if not nodes[key]["children"]]
    active_leaf = None
    if leaves:
        active_leaf = max(leaves, key=lambda item: (nodes[item]["timestamp"], nodes[item]["sequence_no"]))
        current: str | None = active_leaf
        while current:
            nodes[current]["active"] = True
            current = nodes[current].get("parent_id") if nodes[current].get("parent_id") in nodes else None
    return {
        "roots": roots,
        "nodes": list(nodes.values()),
        "active_event_ids": [node["id"] for node in nodes.values() if node["active"]],
        "active_leaf_id": active_leaf,
    }
