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


MERGED_RANGE_MAX_CHARS = 3000


def _merge_intervals(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    normalized = sorted((int(start), int(end)) for start, end in intervals if int(end) > int(start) >= 0)
    merged: list[tuple[int, int]] = []
    for start, end in normalized:
        if merged and start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def _subtract_intervals(base: list[tuple[int, int]], excluded: list[tuple[int, int]]) -> list[tuple[int, int]]:
    excluded_merged = _merge_intervals(excluded)
    remaining: list[tuple[int, int]] = []
    for start, end in _merge_intervals(base):
        cursor = start
        for ex_start, ex_end in excluded_merged:
            if ex_end <= cursor:
                continue
            if ex_start >= end:
                break
            if ex_start > cursor:
                remaining.append((cursor, min(ex_start, end)))
            cursor = max(cursor, ex_end)
            if cursor >= end:
                break
        if cursor < end:
            remaining.append((cursor, end))
    return remaining


def _intervals_overlap(a: list[tuple[int, int]], b: list[tuple[int, int]]) -> bool:
    return any(start_a < end_b and start_b < end_a for start_a, end_a in a for start_b, end_b in b)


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
        with self.store._lock, self.store._write_tx():
            self.store.conn.execute(
                "INSERT INTO canvases(id,task_id,title,current_revision,created_at,updated_at) VALUES (?,?,?,?,?,?)",
                (canvas_id, task_id, title, 1, now, now),
            )
            self._insert_revision(canvas_id, 1, graph_data)
        return self.get_canvas(canvas_id) or {}

    def _insert_revision(
        self, canvas_id: str, revision: int, graph_data: dict[str, Any],
        previous: dict[str, Any] | None = None,
    ) -> None:
        # Autosave can send the original node again without server-generated IDs.
        prior = {n["id"]: n["data"] for n in (previous or {}).get("nodes", []) if n["type"] == "session"}
        for node in graph_data["nodes"]:
            if node["type"] != "session":
                continue
            data = node["data"]
            if data.setdefault("mode", "snapshot") == "live":
                data.pop("event_ids", None)
                continue
            if data.get("event_ids") is not None:
                continue
            old = prior.get(node["id"], {})
            if old.get("session_id") == data["session_id"] and old.get("event_ids") is not None:
                data["event_ids"] = old["event_ids"]
            else:
                data["event_ids"] = [row["id"] for row in self.store.conn.execute(
                    "SELECT id FROM events WHERE session_id=? ORDER BY sequence_no,timestamp,id",
                    (data["session_id"],),
                )]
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
        return self.canvas_page(task_id, limit)["items"]

    def canvas_page(self, task_id: str, limit: int, cursor: str | None = None, *, scope: str = "") -> dict[str, Any]:
        size = max(1, min(limit, 100))
        args: list[Any] = [task_id]
        boundary = ""
        binding = {"kind": "canvas-list", "task": task_id, "scope": scope}
        if cursor:
            try:
                token = self.store._decode_cursor(cursor)
                if any(token.get(k) != v for k, v in binding.items()) or not all(
                    isinstance(token.get(k), str) for k in ("updated_at", "id")
                ):
                    raise ValueError
            except ValueError as exc:
                raise CanvasError("STALE_CURSOR", "canvas query or authorization changed") from exc
            boundary = " AND (c.updated_at, c.id) < (?, ?)"
            args.extend([token["updated_at"], token["id"]])
        with self.store._lock:
            rows = self.store.conn.execute(
                """SELECT c.*, r.graph_json FROM canvases c JOIN canvas_revisions r
                   ON r.canvas_id=c.id AND r.revision=c.current_revision WHERE c.task_id=?"""
                + boundary + " ORDER BY c.updated_at DESC, c.id DESC LIMIT ?", (*args, size + 1)
            ).fetchall()
        items = []
        for row in rows[:size]:
            item = dict(row)
            nodes = json.loads(item.pop("graph_json"))["nodes"]
            item["outputs"] = [{"id": n["id"], "label": n.get("label") or n["id"]} for n in nodes if n["type"] == "context"]
            items.append(item)
        next_cursor = None
        if len(rows) > size:
            next_cursor = self.store._encode_cursor({**binding, "updated_at": items[-1]["updated_at"], "id": items[-1]["id"]})
        return {"items": items, "has_more": bool(next_cursor), "next_cursor": next_cursor, "warnings": []}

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
        with self.store._lock, self.store._write_tx():
            self._insert_revision(canvas_id, revision, graph_data, canvas["graph"])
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
                if data.get("mode", "snapshot") not in ("snapshot", "live"):
                    errors.append(f"invalid session mode on {node.id}")
                ids = data.get("event_ids")
                if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)):
                    errors.append(f"invalid session event_ids on {node.id}")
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

    def _evidence_excluded(self, source: dict[str, Any], excluded: dict[str, list[tuple[int, int]]]) -> bool:
        event_id = source.get("event_id")
        spans = excluded.get(event_id, [])
        if not spans:
            return False
        event = self.store.get_event(event_id)
        text = str((event or {}).get("content_text") or "")
        quote = str(source.get("quote") or "")
        start = source.get("start_offset")
        if not isinstance(start, int) or text[start:start + len(quote)] != quote:
            start = text.find(quote)
        if not quote or start < 0:
            return True
        return _intervals_overlap([(start, start + len(quote))], spans)

    def _resolve_node_event_spans(
        self,
        node: Any,
        *,
        check_hash: bool,
    ) -> tuple[list[tuple[dict[str, Any], int, int, bool]], list[dict[str, Any]], list[dict[str, Any]]]:
        """Expand a session/excerpt node into (event, start, end, full_event) spans."""
        data = node.data or {}
        resolved: list[tuple[dict[str, Any], int, int, bool]] = []
        invalid: list[dict[str, Any]] = []
        omitted: list[dict[str, Any]] = []
        if node.type == "session":
            events, _coverage = self.store.materialize_session_events(str(data.get("session_id")))
            selected_ids = set(data.get("event_ids") or [])
            if data.get("event_ids") is not None:
                events = [event for event in events if event["id"] in selected_ids]
            for event in events:
                text = str(event.get("content_text") or "")
                resolved.append((event, 0, len(text), True))
            return resolved, invalid, omitted
        if node.type != "excerpt":
            return resolved, invalid, omitted
        events = self.store.events_by_ids([str(item) for item in data.get("event_ids") or []])
        ranges = data.get("ranges") or {}
        for event in events:
            full_text = str(event.get("content_text") or "")
            info = ranges.get(event["id"]) if isinstance(ranges, dict) else None
            start = int((info or {}).get("start", data.get("start_offset", 0)) or 0)
            raw_end = (info or {}).get("end", data.get("end_offset"))
            end = len(full_text) if raw_end is None else int(raw_end)
            start = max(0, min(start, len(full_text)))
            end = max(start, min(end, len(full_text)))
            if check_hash:
                expected_hash = (info or {}).get("hash") or data.get("text_hash")
                if expected_hash and expected_hash != sha_text(full_text[start:end]):
                    invalid.append({"node_id": node.id, "event_id": event["id"], "reason": "SOURCE_CHANGED"})
                    omitted.append({"node_id": node.id, "event_id": event["id"], "reason": "source text hash changed"})
                    continue
            resolved.append((event, start, end, start == 0 and end == len(full_text)))
        return resolved, invalid, omitted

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
                pinned_votes[edge.source] = pinned_votes.get(edge.source, False) or edge.pinned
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
                        if (edge.pinned or pinned_votes.get(downstream)) and not pinned_votes.get(edge.source):
                            pinned_votes[edge.source] = True
                            changed = True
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
            elif node_id in include_votes:
                states[node_id] = "include"
        excluded = [node for node in upstream.values() if states.get(node.id) == "exclude"]
        referenced = [node for node in upstream.values() if states.get(node.id) == "reference"]
        included = [
            node for node in upstream.values()
            if node.type != "context" and states.get(node.id) == "include" and node.id not in exclude_votes
        ]
        # Resolve fixed ranges first so only the unpinned remainder is deduplicated.
        order = {node.id: i for i, node in enumerate(graph.nodes)}
        included.sort(key=lambda node: (not pinned_votes.get(node.id, False), order[node.id]))
        excluded_ids = {node.id for node in excluded}
        warnings: list[str] = []
        omitted: list[dict[str, Any]] = []
        invalid: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        claims: list[dict[str, Any]] = []
        evidence: list[dict[str, Any]] = []

        # Expand every excluded node into underlying event spans / memory /
        # artifact ids first, so exclusion wins even when another included node
        # (e.g. a whole session) pulls in the same underlying data.
        excluded_event_spans: dict[str, list[tuple[int, int]]] = {}
        excluded_full_events: set[str] = set()
        excluded_memory_ids: set[str] = set()
        excluded_artifact_ids: set[str] = set()
        for node in excluded:
            data = node.data or {}
            if node.type in {"session", "excerpt"}:
                entries, _invalid, _omitted = self._resolve_node_event_spans(node, check_hash=False)
                for event, start, end, full_event in entries:
                    if full_event:
                        excluded_full_events.add(str(event["id"]))
                    excluded_event_spans.setdefault(str(event["id"]), []).append((start, end))
            elif node.type == "memory":
                memory_id = str(data.get("memory_id") or "")
                if memory_id:
                    excluded_memory_ids.add(memory_id)
            elif node.type == "artifact":
                artifact_id = str(data.get("artifact_id") or "")
                if artifact_id:
                    excluded_artifact_ids.add(artifact_id)
        excluded_event_spans = {event_id: _merge_intervals(spans) for event_id, spans in excluded_event_spans.items()}

        pinned_conflicts = [
            node.id for node in excluded
            if pinned_votes.get(node.id) or (edge_by_source.get(node.id) and edge_by_source[node.id].pinned)
        ]
        for node in included:
            if node.id in pinned_conflicts or not pinned_votes.get(node.id):
                continue
            data = node.data or {}
            conflict = False
            if node.type in {"session", "excerpt"}:
                entries, _invalid, _omitted = self._resolve_node_event_spans(node, check_hash=False)
                conflict = any(
                    str(event["id"]) in excluded_full_events
                    or _intervals_overlap([(start, end)], excluded_event_spans.get(str(event["id"]), []))
                    for event, start, end, _full in entries
                )
            elif node.type == "memory":
                conflict = str(data.get("memory_id") or "") in excluded_memory_ids
            elif node.type == "artifact":
                conflict = str(data.get("artifact_id") or "") in excluded_artifact_ids
            if conflict:
                pinned_conflicts.append(node.id)

        seen_event_spans: dict[str, list[tuple[int, int]]] = {}
        seen_empty_events: set[str] = set()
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
                entries, node_invalid, node_omitted = self._resolve_node_event_spans(node, check_hash=True)
                invalid.extend(node_invalid)
                omitted.extend(node_omitted)
                resolved: list[tuple[dict[str, Any], str, dict[str, Any]]] = []
                for event, start, end, _full in entries:
                    event_id = str(event["id"])
                    full_text = str(event.get("content_text") or "")
                    excluded_spans = excluded_event_spans.get(event_id, [])
                    partially_excluded = _intervals_overlap([(start, end)], excluded_spans)
                    if event_id in excluded_full_events:
                        remaining: list[tuple[int, int]] = []
                    else:
                        remaining = _subtract_intervals([(start, end)], excluded_spans)
                    if not remaining:
                        if event_id in excluded_full_events or partially_excluded:
                            omitted.append({"node_id": node.id, "event_id": event_id, "reason": "excluded for this output"})
                        elif event_id in seen_empty_events:
                            omitted.append({"node_id": node.id, "event_id": event_id, "reason": "duplicate excerpt merged"})
                        else:
                            seen_empty_events.add(event_id)
                            resolved.append((event, "", {"start_offset": 0, "end_offset": 0, "partial": False}))
                        continue
                    if event_id in excluded_full_events or partially_excluded:
                        omitted.append({"node_id": node.id, "event_id": event_id, "reason": "excluded by event range"})
                    for slice_start, slice_end in remaining:
                        fresh = _subtract_intervals(
                            [(slice_start, slice_end)], seen_event_spans.get(event_id, [])
                        )
                        if not fresh:
                            omitted.append({"node_id": node.id, "event_id": event_id, "reason": "duplicate excerpt merged"})
                            continue
                        seen_event_spans[event_id] = _merge_intervals(seen_event_spans.get(event_id, []) + fresh)
                        for fresh_start, fresh_end in fresh:
                            text = full_text[fresh_start:fresh_end]
                            partial = not (fresh_start == 0 and fresh_end == len(full_text))
                            if partial and not text.strip():
                                continue
                            resolved.append(
                                (event, text, {"start_offset": fresh_start, "end_offset": fresh_end, "partial": partial})
                            )
                pinned = bool(pinned_votes.get(node.id))
                for group_index, group in enumerate(self._merge_event_ranges(resolved)):
                    group_events = [event for event, _text, _meta in group]
                    texts = [text for _event, text, _meta in group]
                    first, last = group_events[0], group_events[-1]
                    item_id = f"{node.id}:excerpt:{group_index}"
                    refs: list[str] = []
                    for event, text, meta in group:
                        refs.append(f"E{len(evidence)+1}")
                        entry = {"ref": refs[-1], "type": "event", "item_id": item_id, "session_id": event.get("session_id"), "event_id": event["id"], "node_id": node.id, "quote": text[:500]}
                        if meta.get("partial"):
                            entry["start_offset"] = meta["start_offset"]
                            entry["end_offset"] = meta["end_offset"]
                        evidence.append(entry)
                    item = {
                        "kind": "excerpt",
                        "item_id": item_id,
                        "node_id": node.id,
                        "event_id": first["id"],
                        "event_ids": [event["id"] for event in group_events],
                        "event_count": len(group_events),
                        "session_id": first.get("session_id"),
                        "text": "\n".join(texts),
                        "timestamp": last.get("timestamp"),
                        "actor": first.get("actor"),
                        "evidence_refs": refs,
                        "pinned": pinned,
                    }
                    (fixed_items if item["pinned"] else normal_items).append(item)
            elif node.type == "memory":
                from services.core.memory_engine.engine import MemoryEngine

                memory_id = str(data.get("memory_id") or "")
                if memory_id in excluded_memory_ids:
                    omitted.append({"node_id": node.id, "memory_id": memory_id, "reason": "excluded for this output"})
                    continue
                memory = MemoryEngine(self.store).get_memory(memory_id)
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
                sources = memory.get("evidence") or []
                if sources and all(self._evidence_excluded(source, excluded_event_spans) for source in sources):
                    omitted.append({"node_id": node.id, "memory_id": memory_id, "reason": "all memory evidence excluded"})
                    if pinned_votes.get(node.id):
                        pinned_conflicts.append(node.id)
                        warnings.append(f"pinned memory has no remaining evidence: {node.id}")
                    continue
                item_id = f"{node.id}:memory:{memory['id']}:{revision}"
                item = {
                    "kind": "memory",
                    "item_id": item_id,
                    "node_id": node.id,
                    "memory_id": memory["id"],
                    "memory_revision": revision,
                    "memory_kind": memory["kind"],
                    "text": memory["content"],
                    "evidence_refs": [f"E{len(evidence)+1}"],
                    "pinned": bool(pinned_votes.get(node.id)),
                }
                (fixed_items if item["pinned"] else normal_items).append(item)
                evidence.append({"ref": item["evidence_refs"][0], "type": "memory", "item_id": item_id, "memory_id": memory["id"], "revision": revision, "node_id": node.id, "quote": memory["content"]})
            elif node.type == "note":
                text = str(data.get("text") or "").strip()
                if text:
                    item_id = f"{node.id}:note"
                    item = {"kind": "note", "item_id": item_id, "node_id": node.id, "text": text, "evidence_refs": [f"E{len(evidence)+1}"], "pinned": bool(pinned_votes.get(node.id))}
                    (fixed_items if item["pinned"] else normal_items).append(item)
                    evidence.append({"ref": item["evidence_refs"][0], "type": "note", "item_id": item_id, "node_id": node.id, "quote": text[:500]})
            elif node.type == "artifact":
                artifact_id = str(data.get("artifact_id") or "")
                if artifact_id and artifact_id in excluded_artifact_ids:
                    omitted.append({"node_id": node.id, "artifact_id": artifact_id, "reason": "excluded for this output"})
                    continue
                label = data.get("display_path") or data.get("path") or data.get("artifact_id") or "artifact"
                item_id = f"{node.id}:artifact:{data.get('artifact_id') or label}"
                ref = f"E{len(evidence)+1}"
                pinned = bool(pinned_votes.get(node.id))
                (fixed_items if pinned else normal_items).append({"kind": "artifact", "item_id": item_id, "node_id": node.id, "text": str(label), "evidence_refs": [ref], "pinned": pinned})
                evidence.append({"ref": ref, "type": "artifact", "item_id": item_id, "node_id": node.id, "artifact_id": data.get("artifact_id"), "quote": str(label)})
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
            "pinned_conflicts": pinned_conflicts,
            "conflicts": conflicts,
            "references": [
                {"node_id": node.id, "type": node.type, "label": node.label}
                for node in referenced
                if self._reference_survives(node, excluded_ids, excluded_full_events, excluded_event_spans, excluded_memory_ids, excluded_artifact_ids)
            ],
            "input_hash": stable_hash(input_material),
            "output_node_id": output_node_id,
            "canvas_revision": revision,
        }
        return result

    def _reference_survives(
        self,
        node: Any,
        excluded_ids: set[str],
        excluded_full_events: set[str],
        excluded_event_spans: dict[str, list[tuple[int, int]]],
        excluded_memory_ids: set[str],
        excluded_artifact_ids: set[str],
    ) -> bool:
        if node.id in excluded_ids:
            return False
        data = node.data or {}
        if node.type == "memory":
            return str(data.get("memory_id") or "") not in excluded_memory_ids
        if node.type == "artifact":
            artifact_id = str(data.get("artifact_id") or "")
            return not artifact_id or artifact_id not in excluded_artifact_ids
        if node.type in {"session", "excerpt"}:
            entries, _invalid, _omitted = self._resolve_node_event_spans(node, check_hash=False)
            for event, start, end, _full in entries:
                event_id = str(event["id"])
                if event_id not in excluded_full_events and _subtract_intervals(
                    [(start, end)], excluded_event_spans.get(event_id, [])
                ):
                    return True
            return False
        return True

    @staticmethod
    def _merge_event_ranges(resolved: list[tuple[dict[str, Any], str, dict[str, Any]]]) -> list[list[tuple[dict[str, Any], str, dict[str, Any]]]]:
        """Group consecutive same-session events into bounded excerpt ranges.

        Merging keeps every event's text and evidence, it only reduces card
        count; the character cap prevents a long session from collapsing into
        a single unreadable blob and preserves independent decisions as
        separate cards once the range grows too large.
        """
        groups: list[list[tuple[dict[str, Any], str, dict[str, Any]]]] = []
        for pair in resolved:
            event, text, _meta = pair
            if groups:
                current = groups[-1]
                last_event = current[-1][0]
                joined_chars = sum(len(item_text) for _event, item_text, _m in current) + len(current)
                if last_event.get("session_id") == event.get("session_id") and joined_chars + len(text) <= MERGED_RANGE_MAX_CHARS:
                    current.append(pair)
                    continue
            groups.append([pair])
        return groups

    def output_summaries(self, canvas_id: str) -> list[dict[str, Any]]:
        canvas = self.get_canvas(canvas_id)
        if not canvas:
            return []
        return [
            {"id": node["id"], "label": node.get("label") or node["id"]}
            for node in canvas["graph"].get("nodes", [])
            if node.get("type") == "context"
        ]
