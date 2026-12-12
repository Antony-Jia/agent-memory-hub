from services.core.intelligence.branches import build_branch_tree


def event(event_id, parent=None, sequence=0):
    return {
        "id": f"db-{event_id}",
        "source_event_id": event_id,
        "event_type": "assistant.message",
        "actor": "assistant",
        "timestamp": f"2026-12-09T10:00:{sequence:02d}+00:00",
        "sequence_no": sequence,
        "parent_event_id": parent,
    }


def test_branch_tree_marks_latest_active_branch():
    tree = build_branch_tree([
        event("root", None, 0),
        event("a", "root", 1),
        event("b", "root", 2),
        event("b1", "b", 3),
    ])
    nodes = {node["id"]: node for node in tree["nodes"]}
    assert set(nodes["root"]["children"]) == {"a", "b"}
    assert nodes["b1"]["active"] is True
    assert nodes["b"]["active"] is True
    assert nodes["root"]["active"] is True
    assert nodes["a"]["active"] is False
