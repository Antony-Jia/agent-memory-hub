from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from packages.contracts.canvases import CanvasGraph, CanvasSaveRequest
from packages.contracts.events import utcnow
from services.core.database.store import SQLiteStore, _json


def stable_hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")).hexdigest()


def sha_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class CanvasError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class CanvasEngine:
    def __init__(self, store: SQLiteStore):
        self.store = store

    def create_canvas(self, task_id: str, title: str, graph: CanvasGraph | None = None) -> dict[str, Any]:
        if not self.store.get_task(task_id):
            raise KeyError("task not found")
        graph = graph or CanvasGraph()
        errors, warnings = self.validate_graph(task_id, graph)
        if errors:
            raise CanvasError("INVALID_ARGUMENT", "; ".join(errors))
        canvas_id = str(uuid.uuid4())
        graph_data = graph.model_dump(mode="json")
        now = utcnow().isoformat()
        with self.store._lock, self.store.conn:
            self.store.conn.execute(
                "INSERT INTO canvases(id,task_id,title,current_revision,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                (canvas_id, task_id, title, 1, now, now),
            )
            self._insert_revision(canvas_id, 1, graph_data)
        return self.get_canvas(canvas_id) or {}

    def _insert_revision(self, canvas_id: str, revision: int, graph_data: dict[str, Any]) -> None:
        graph_hash = stable_hash(graph_data)
        self.store.conn.execute(
            "INSERT INTO canvas_revisions(canvas_id,revision,graph_json,graph_hash) VALUES (?,?,?,?)",
            (canvas_id, revision, _json(graph_data), graph_hash),
        )
        for node in graph_data.get("nodes", []):
            ref_type = node.get("type")
            data = node.get("data") or {}
            ref_id = None
            ref_revision = None
            if ref_type == "session":
                ref_id = data.get("session_id")
            elif ref_type == "excerpt":
                ref_id = ",".join(data.get("event_ids") or [])
            elif ref_type == "memory":
                ref_id = data.get("memory_id")
                ref_revision = data.get("revision")
            elif ref_type == "artifact":
                ref_id = data.get("artifact_id")
            if ref_id:
                self.store.conn.execute(
                    "INSERT INTO canvas_refs(canvas_id,revision,node_id,ref_type,ref_id,ref_revision) VALUES (?,?,?,?,?,?)",
                    (canvas_id, revision, node["id"], ref_type, str(ref_id), ref_revision),
                )

    def list_canvases(self, task_id: str, limit: int = 20) -> list[dict[str, Any]]:
        with self.store._lock:
            rows = self.store.conn.execute(
                "SELECT * FROM canvases WHERE task_id=? ORDER BY updated_at DESC LIMIT ?",
                (task_id, max(1, min(limit, 100))),
            ).fetchall()
        output = []
        for row in rows:
            canvas = self.get_canvas(row["id"]) or {}
            outputs = [
                {"id": node["id"], "label": node.get("label") or node["id"]}
                for node in canvas.get("graph", {}).get("nodes", [])
                if node.get("type") == "context"
            ]
            item = dict(row)
            item["outputs"] = outputs
            output.append(item)
        return output

    def get_canvas(self, canvas_id: str, revision: int | None = None) -> dict[str, Any] | None:
        with self.store._lock:
            row = self.store.conn.execute("SELECT * FROM canvases WHERE id=?", (canvas_id,)).fetchone()
            if not row:
                return None
            revision = revision or int(row["current_revision"])
            rev = self.store.conn.execute(
                "SELECT * FROM canvas_revisions WHERE canvas_id=? AND revision=?",
                (canvas_id, revision),
            ).fetchone()
            if not rev:
                return None
        graph = json.loads(rev["graph_json"] or "{}")
        errors, warnings = self.validate_graph(row["task_id"], CanvasGraph.model_validate(graph), raise_missing=False)
        return {
            **dict(row),
            "revision": revision,
            "graph": graph,
            "graph_hash": rev["graph_hash"],
            "validation": {"errors": errors, "warnings": warnings},
        }

    def save_canvas(self, canvas_id: str, request: CanvasSaveRequest) -> dict[str, Any]:
        canvas = self.get_canvas(canvas_id)
        if not canvas:
            raise KeyError("canvas not found")
        if int(canvas["current_revision"]) != int(request.base_revision):
            raise CanvasError("REVISION_CONFLICT", "canvas revision changed")
        graph = CanvasGraph(nodes=request.nodes, edges=request.edges, viewport=request.viewport)
        errors, warnings = self.validate_graph(canvas["task_id"], graph)
        if errors:
            raise CanvasError("INVALID_ARGUMENT", "; ".join(errors))
        revision = int(canvas["current_revision"]) + 1
        graph_data = graph.model_dump(mode="json")
        with self.store._lock, self.store.conn:
            self._insert_revision(canvas_id, revision, graph_data)
            self.store.conn.execute(
                "UPDATE canvases SET current_revision=?, title=COALESCE(?,title), updated_at=? WHERE id=?",
                (revision, request.title, utcnow().isoformat(), canvas_id),
            )
        return self.get_canvas(canvas_id) or {}

    def validate_graph(self, task_id: str, graph: CanvasGraph, *, raise_missing: bool = True) -> tuple[list[str], list[str]]:
        errors: list[str] = []
        warnings: list[str] = []
        node_ids: set[str] = set()
        task = self.store.get_task(task_id) or {}
        project_id = task.get("project_id")
        for node in graph.nodes:
            if node.id in node_ids:
                errors.append(f"duplicate node id: {node.id}")
            node_ids.add(node.id)
            data = node.data or {}
            if node.type == "session":
                session = self.store.get_session(str(data.get("session_id") or ""))
                if not session:
                    (errors if raise_missing else warnings).append(f"missing session reference on {node.id}")
                elif project_id and session.get("project_id") and session.get("project_id") != project_id:
                    errors.append(f"cross-project session reference on {node.id}")
            elif node.type == "excerpt":
                for event_id in data.get("event_ids") or []:
                    event = self.store.get_event(str(event_id))
                    if not event:
                        (errors if raise_missing else warnings).append(f"missing event reference {event_id} on {node.id}")
                    elif project_id:
                        session = self.store.get_session(str(event.get("session_id") or "")) or {}
                        if session.get("project_id") and session.get("project_id") != project_id:
                            errors.append(f"cross-project event reference on {node.id}")
            elif node.type == "memory":
                memory_id = str(data.get("memory_id") or "")
                try:
                    from services.core.memory_engine.engine import MemoryEngine

                    memory = MemoryEngine(self.store).get_memory(memory_id)
                except Exception:
                    memory = None
                if not memory:
                    (errors if raise_missing else warnings).append(f"missing memory reference on {node.id}")
                elif memory.get("scope") == "project" and project_id and memory.get("scope_id") != project_id:
                    errors.append(f"cross-project memory reference on {node.id}")
                elif memory.get("scope") == "task" and memory.get("scope_id") != task_id:
                    errors.append(f"cross-task memory reference on {node.id}")
                elif data.get("revision") and int(data["revision"]) != int(memory["current_revision"]):
                    warnings.append(f"memory revision changed on {node.id}")
                elif memory.get("state") in {"superseded", "expired", "archived", "rejected"} or (memory.get("expires_at") and str(memory.get("expires_at")) <= utcnow().isoformat()):
                    warnings.append(f"memory is not active on {node.id}")
            elif node.type == "artifact":
                artifact_id = str(data.get("artifact_id") or "")
                if artifact_id:
                    with self.store._lock:
                        found = self.store.conn.execute("SELECT id FROM artifacts WHERE id=?", (artifact_id,)).fetchone()
                    if not found:
                        (errors if raise_missing else warnings).append(f"missing artifact reference on {node.id}")
        for edge in graph.edges:
            if edge.source == edge.target:
                errors.append(f"self edge is forbidden: {edge.source}")
            if edge.source not in node_ids:
                errors.append(f"edge source does not exist: {edge.source}")
            if edge.target not in node_ids:
                errors.append(f"edge target does not exist: {edge.target}")
        adjacency: dict[str, list[str]] = {}
        for edge in graph.edges:
            adjacency.setdefault(edge.source, []).append(edge.target)
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(node_id: str) -> bool:
            if node_id in visiting:
                return True
            if node_id in visited:
                return False
            visiting.add(node_id)
            for target in adjacency.get(node_id, []):
                if visit(target):
                    return True
            visiting.remove(node_id)
            visited.add(node_id)
            return False

        if any(visit(node.id) for node in graph.nodes):
            errors.append("canvas graph contains a cycle")

        # Non-output nodes must have a path to at least one context output.
        # Otherwise saving them would look successful while silently making the
        # user's selection irrelevant to every generated handoff.
        incoming: dict[str, list[str]] = {}
        outputs: list[str] = []
        for node in graph.nodes:
            if node.type == "context":
                outputs.append(node.id)
        for edge in graph.edges:
            if edge.source in node_ids and edge.target in node_ids:
                incoming.setdefault(edge.target, []).append(edge.source)
        reachable: set[str] = set(outputs)
        stack = list(outputs)
        while stack:
            current = stack.pop()
            for source in incoming.get(current, []):
                if source not in reachable:
                    reachable.add(source)
                    stack.append(source)
        for node in graph.nodes:
            if node.type != "context" and node.id not in reachable:
                errors.append(f"dangling node is not connected to an output: {node.id}")
        return errors, warnings

    def _upstream(self, graph: CanvasGraph, output_node_id: str) -> tuple[dict[str, Any], dict[str, list[Any]]]:
        nodes = {node.id: node for node in graph.nodes}
        if output_node_id not in nodes:
            raise CanvasError("NOT_FOUND", "output node not found")
        if nodes[output_node_id].type != "context":
            raise CanvasError("INVALID_ARGUMENT", "output_node_id must reference a context node")
        incoming: dict[str, list[Any]] = {}
        for edge in graph.edges:
            incoming.setdefault(edge.target, []).append(edge)
        upstream_nodes: dict[str, Any] = {}

        def walk(node_id: str) -> None:
            for edge in incoming.get(node_id, []):
                if edge.source in upstream_nodes:
                    continue
                upstream_nodes[edge.source] = nodes[edge.source]
                walk(edge.source)

        walk(output_node_id)
        return upstream_nodes, incoming

    def preview(self, canvas_id: str, revision: int, output_node_id: str) -> dict[str, Any]:
        canvas = self.get_canvas(canvas_id, revision)
        if not canvas:
            raise KeyError("canvas or revision not found")
        task = self.store.get_task(canvas["task_id"])
        if not task:
            raise KeyError("task not found")
        graph = CanvasGraph.model_validate(canvas["graph"])
        upstream, incoming = self._upstream(graph, output_node_id)
        direct_edges = incoming.get(output_node_id, [])
        edge_by_source = {edge.source: edge for edge in direct_edges}

        # Resolve edge semantics across the whole upstream DAG, not only the
        # output's direct inputs. Exclusion is intentionally dominant: once a
        # source is excluded for this output, a duplicate include path cannot
        # silently restore it. Include/reference propagate only through an
        # included downstream node.
        states: dict[str, str] = {}
        include_votes: dict[str, bool] = {}
        exclude_votes: dict[str, bool] = {}
        pinned_votes: dict[str, bool] = {}
        for edge in direct_edges:
            states[edge.source] = edge.type
            if edge.type == "include":
                include_votes[edge.source] = True
                pinned_votes[edge.source] = bool(edge.pinned)
            elif edge.type == "exclude":
                exclude_votes[edge.source] = True
        changed = True
        while changed:
            changed = False
            for downstream, state in list(states.items()):
                for edge in incoming.get(downstream, []):
                    if edge.source not in upstream:
                        continue
                    candidate: str | None = None
                    if edge.type == "exclude" or state == "exclude":
                        candidate = "exclude"
                        exclude_votes[edge.source] = True
                    elif state == "include" and edge.type == "include":
                        candidate = "include"
                        include_votes[edge.source] = True
                        pinned_votes[edge.source] = pinned_votes.get(edge.source, False) or bool(edge.pinned)
                    elif edge.type == "reference":
                        candidate = "reference"
                    if candidate == "exclude" and states.get(edge.source) != "exclude":
                        states[edge.source] = "exclude"
                        changed = True
                    elif candidate and edge.source not in states:
                        states[edge.source] = candidate
                        changed = True
        for node_id, state in list(states.items()):
            if node_id in exclude_votes:
                states[node_id] = "exclude"
        excluded = [node for node in upstream.values() if states.get(node.id) == "exclude"]
        referenced = [node for node in upstream.values() if states.get(node.id) == "reference"]
        included = [
            node for node in upstream.values()
            if node.type != "context" and states.get(node.id) == "include" and node.id not in exclude_votes
        ]
        excluded_ids = {node.id for node in excluded}
        pinned_conflicts = [
            node.id for node in excluded
            if pinned_votes.get(node.id) or (edge_by_source.get(node.id) and edge_by_source[node.id].pinned)
        ]
        warnings: list[str] = []
        omitted: list[dict[str, Any]] = []
        invalid: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        claims: list[dict[str, Any]] = []
        evidence: list[dict[str, Any]] = []
        seen_events: set[str] = set()
        seen_memories: set[tuple[str, int]] = set()
        fixed_items: list[dict[str, Any]] = []
        normal_items: list[dict[str, Any]] = []
        for node in pinned_conflicts:
            warnings.append(f"pinned input conflicts with exclude edge: {node}")
        for node in excluded:
            omitted.append({"node_id": node.id, "type": node.type, "reason": "excluded for this output"})
        for node in included:
            if node.id in excluded_ids:
                continue
            data = node.data or {}
            if node.type in {"session", "excerpt"}:
                events: list[dict[str, Any]] = []
                if node.type == "session":
                    events, _coverage = self.store.materialize_session_events(str(data.get("session_id")))
                    selected_ids = set(data.get("event_ids") or [])
                    if selected_ids:
                        events = [event for event in events if event["id"] in selected_ids]
                else:
                    events = self.store.events_by_ids([str(item) for item in data.get("event_ids") or []])
                ranges = data.get("ranges") or {}
                for event in events:
                    text = str(event.get("content_text") or "")
                    if node.type == "excerpt":
                        info = ranges.get(event["id"]) if isinstance(ranges, dict) else None
                        start = int((info or {}).get("start", data.get("start_offset", 0)) or 0)
                        end = int((info or {}).get("end", data.get("end_offset", len(text))) or len(text))
                        text = text[start:end]
                        expected_hash = (info or {}).get("hash") or data.get("text_hash")
                        if expected_hash and expected_hash != sha_text(text):
                            invalid.append({"node_id": node.id, "event_id": event["id"], "reason": "SOURCE_CHANGED"})
                            omitted.append({"node_id": node.id, "event_id": event["id"], "reason": "source text hash changed"})
                            continue
                    key = f"{event['id']}:{text}"
                    if key in seen_events:
                        omitted.append({"node_id": node.id, "event_id": event["id"], "reason": "duplicate excerpt merged"})
                        continue
                    seen_events.add(key)
                    item = {
                        "kind": "excerpt",
                        "node_id": node.id,
                        "event_id": event["id"],
                        "session_id": event.get("session_id"),
                        "text": text,
                        "timestamp": event.get("timestamp"),
                        "actor": event.get("actor"),
                        "pinned": bool((edge_by_source.get(node.id) or {}).pinned if edge_by_source.get(node.id) else False),
                    }
                    (fixed_items if item["pinned"] else normal_items).append(item)
                    evidence.append({"ref": f"E{len(evidence)+1}", "type": "event", "session_id": event.get("session_id"), "event_id": event["id"], "node_id": node.id, "quote": text[:500]})
            elif node.type == "memory":
                from services.core.memory_engine.engine import MemoryEngine

                memory = MemoryEngine(self.store).get_memory(str(data.get("memory_id")))
                revision = int(data.get("revision") or 1)
                if not memory:
                    invalid.append({"node_id": node.id, "reason": "memory missing"})
                    omitted.append({"node_id": node.id, "reason": "memory missing"})
                    continue
                key = (memory["id"], revision)
                if key in seen_memories:
                    omitted.append({"node_id": node.id, "memory_id": memory["id"], "reason": "duplicate memory merged"})
                    continue
                seen_memories.add(key)
                expired = bool(memory.get("expires_at") and str(memory.get("expires_at")) <= utcnow().isoformat())
                active = memory["state"] == "confirmed" and not expired and not memory.get("conflicts") and revision == int(memory["current_revision"])
                if not active:
                    invalid.append({"node_id": node.id, "memory_id": memory["id"], "reason": "memory is stale, superseded or conflicted"})
                    omitted.append({"node_id": node.id, "memory_id": memory["id"], "reason": "memory is not currently valid"})
                    if memory.get("conflicts"):
                        conflicts.extend(memory["conflicts"])
                    continue
                item = {
                    "kind": "memory",
                    "node_id": node.id,
                    "memory_id": memory["id"],
                    "memory_revision": revision,
                    "memory_kind": memory["kind"],
                    "text": memory["content"],
                    "pinned": bool((edge_by_source.get(node.id) or {}).pinned if edge_by_source.get(node.id) else False),
                }
                (fixed_items if item["pinned"] else normal_items).append(item)
                evidence.append({"ref": f"E{len(evidence)+1}", "type": "memory", "memory_id": memory["id"], "revision": revision, "node_id": node.id, "quote": memory["content"]})
            elif node.type == "note":
                text = str(data.get("text") or "").strip()
                if text:
                    item = {"kind": "note", "node_id": node.id, "text": text, "pinned": bool((edge_by_source.get(node.id) or {}).pinned if edge_by_source.get(node.id) else False)}
                    (fixed_items if item["pinned"] else normal_items).append(item)
                    evidence.append({"ref": f"E{len(evidence)+1}", "type": "note", "node_id": node.id, "quote": text[:500]})
            elif node.type == "artifact":
                label = data.get("display_path") or data.get("path") or data.get("artifact_id") or "artifact"
                normal_items.append({"kind": "artifact", "node_id": node.id, "text": str(label), "pinned": False})
                evidence.append({"ref": f"E{len(evidence)+1}", "type": "artifact", "node_id": node.id, "artifact_id": data.get("artifact_id"), "quote": str(label)})
        ordered_items = [*fixed_items, *normal_items]
        lines = [
            f"# 上下文交接：{task.get('title')}",
            "",
            "## 目标",
            "",
            str(task.get("objective") or "继续当前任务"),
            "",
            f"任务 ID：`amh-task:{task['id']}`",
            "",
            "## 有效决定与约束",
            "",
        ]
        important = [item for item in ordered_items if item.get("kind") in {"memory", "note"}]
        lines.extend(f"- {item['text']}" for item in important or [{"text": "暂无"}])
        lines.extend(["", "## 关键原文与进展", ""])
        excerpt_items = [item for item in ordered_items if item.get("kind") == "excerpt"]
        lines.extend(f"- {item['text']}" for item in excerpt_items or [{"text": "暂无"}])
        artifact_items = [item for item in ordered_items if item.get("kind") == "artifact"]
        if artifact_items:
            lines.extend(["", "## 相关产物", ""])
            lines.extend(f"- {item['text']}" for item in artifact_items)
        lines.extend(["", "## 下一步", "", "根据上述约束继续执行，并在行动前核对冲突和失效来源。", ""])
        text = "\n".join(lines)
        input_material = {
            "task_id": task["id"],
            "canvas_id": canvas_id,
            "canvas_revision": revision,
            "output_node_id": output_node_id,
            "graph_hash": canvas["graph_hash"],
            "items": ordered_items,
        }
        result = {
            "task": task,
            "text": text,
            "items": ordered_items,
            "claims": claims,
            "evidence": evidence,
            "omitted": omitted,
            "warnings": warnings + [item.get("warning") for item in invalid if item.get("warning")],
            "invalid": invalid,
            "conflicts": conflicts,
            "references": [{"node_id": node.id, "type": node.type, "label": node.label} for node in referenced],
            "input_hash": stable_hash(input_material),
            "output_node_id": output_node_id,
            "canvas_revision": revision,
        }
        return result

    def output_summaries(self, canvas_id: str) -> list[dict[str, Any]]:
        canvas = self.get_canvas(canvas_id)
        if not canvas:
            return []
        return [
            {"id": node["id"], "label": node.get("label") or node["id"]}
            for node in canvas["graph"].get("nodes", [])
            if node.get("type") == "context"
        ]
