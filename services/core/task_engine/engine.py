from __future__ import annotations

import difflib
import math
import re
from datetime import datetime, timezone
from typing import Any

from services.core.database.store import SQLiteStore

GENERATED_PARTS = {"node_modules", "dist", "build", "target", ".venv", "__pycache__", ".next", "coverage"}


def parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def char_bigrams(text: str) -> set[str]:
    compact = re.sub(r"\s+", "", (text or "").lower())
    if len(compact) < 2:
        return {compact} if compact else set()
    return {compact[index:index + 2] for index in range(len(compact) - 1)}


def text_similarity(left: str, right: str) -> float:
    a = char_bigrams(left)
    b = char_bigrams(right)
    if a and b:
        return len(a & b) / len(a | b)
    return difflib.SequenceMatcher(None, left.lower(), right.lower()).ratio() if left and right else 0.0


def normalized_path(path: str | None) -> str | None:
    if not path:
        return None
    parts = [part for part in str(path).replace("\\", "/").split("/") if part and part not in {".", ".."}]
    if any(part in GENERATED_PARTS for part in parts):
        return None
    return "/".join(parts[-4:]).lower()


def path_set(rows: list[dict[str, Any]]) -> set[str]:
    return {item for item in (normalized_path(row.get("path")) for row in rows) if item}


class TaskEngine:
    def __init__(self, store: SQLiteStore):
        self.store = store

    def candidate_links(self, session: dict[str, Any], tasks: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        tasks = tasks if tasks is not None else self.store.list_tasks()
        candidates: list[dict[str, Any]] = []
        title = session.get("title") or ""
        for task in tasks:
            score = 0.0
            reasons: list[str] = []
            signals: dict[str, float] = {}
            metadata = task.get("metadata") or {}
            explicit_id = metadata.get("explicit_task_id") or metadata.get("task_id")
            explicit_marker = f"amh-task:{task['id']}"
            source_text = str(session.get("source_metadata", "")) + " " + str(session.get("title") or "")
            if (explicit_id and explicit_id in source_text) or explicit_marker in source_text:
                score = 1.0
                reasons.append("显式任务 ID")
                signals["explicit"] = 1.0
            else:
                if task.get("project_id") and session.get("project_id"):
                    if task.get("project_id") != session.get("project_id"):
                        continue
                    score += 0.25
                    signals["project"] = 1.0
                    reasons.append("项目一致")
                elif task.get("project_id") and not session.get("project_id"):
                    signals["project"] = 0.0
                objective = " ".join(filter(None, [task.get("title"), task.get("objective")]))
                similarity = text_similarity(title, objective)
                score += similarity * 0.30
                signals["text"] = similarity
                if similarity > 0.12:
                    reasons.append(f"标题/目标相似度 {similarity:.2f}")
                session_paths = path_set(self.store.list_artifacts(session_id=session.get("id"), limit=200)) if session.get("id") else set()
                task_paths = path_set(self.store.list_artifacts(task_id=task.get("id"), limit=200)) if task.get("id") else set()
                overlap = len(session_paths & task_paths) / len(session_paths | task_paths) if session_paths and task_paths else 0.0
                score += overlap * 0.25
                signals["files"] = overlap
                if overlap:
                    reasons.append(f"修改文件重叠 {overlap:.2f}")
                user_hit = self._user_message_hit(session.get("id"), objective)
                score += user_hit * 0.15
                signals["user_messages"] = user_hit
                if user_hit:
                    reasons.append("近期用户消息命中")
                closeness = self._time_closeness(session.get("updated_at"), task.get("updated_at"))
                score += closeness * 0.05
                signals["time"] = closeness
                if closeness > 0.5:
                    reasons.append("时间接近")
            threshold = 0.25 if signals.get("explicit") else 0.45
            if score >= threshold:
                candidates.append(
                    {
                        "task_id": task["id"],
                        "confidence": min(score, 0.99),
                        "reasons": reasons[:3],
                        "signals": signals,
                        "snippet": self._snippet(session, task),
                    }
                )
        return sorted(candidates, key=lambda item: item["confidence"], reverse=True)

    def _user_message_hit(self, session_id: str | None, objective: str) -> float:
        if not session_id or not objective.strip():
            return 0.0
        events, _coverage = self.store.materialize_session_events(session_id)
        users = [event for event in events if event.get("actor") == "user"][-20:]
        if not users:
            return 0.0
        best = max((text_similarity(str(event.get("content_text") or ""), objective) for event in users), default=0.0)
        return min(1.0, best * 2) if best >= 0.08 else 0.0

    def _time_closeness(self, session_time: Any, task_time: Any) -> float:
        left = parse_time(session_time)
        right = parse_time(task_time)
        if not left or not right:
            return 0.0
        days = abs((left - right).total_seconds()) / 86400
        return math.exp(-days / 7)

    def _snippet(self, session: dict[str, Any], task: dict[str, Any]) -> str | None:
        events, _coverage = self.store.materialize_session_events(session["id"]) if session.get("id") else ([], {})
        objective = " ".join(filter(None, [task.get("title"), task.get("objective")]))
        best: tuple[float, str | None] = (0.0, None)
        for event in reversed(events[-100:]):
            text = str(event.get("content_text") or "").strip()
            if not text:
                continue
            score = text_similarity(text, objective)
            if score > best[0]:
                best = (score, text[:240])
        return best[1]

    def candidates_for_task(self, task_id: str, *, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:
        task = self.store.get_task(task_id)
        if not task:
            raise KeyError("task not found")
        offset = 0
        if cursor:
            try:
                payload = self.store._decode_cursor(cursor)
                if payload.get("kind") != "task-candidates" or payload.get("task_id") != task_id:
                    raise ValueError
                offset = int(payload.get("offset") or 0)
            except (ValueError, TypeError) as exc:
                raise ValueError("STALE_CURSOR: invalid candidate cursor") from exc
        linked = {session["id"] for session in task.get("sessions", [])}
        reviews = self.store.task_candidate_reviews(task_id)
        scanned: list[dict[str, Any]] = []
        page_offset = 0
        while True:
            page = self.store.list_sessions(limit=200, offset=page_offset)
            if not page:
                break
            scanned.extend(page)
            if len(page) < 200:
                break
            page_offset += 200
        ranked: list[dict[str, Any]] = []
        for session in scanned:
            if session["id"] in linked:
                continue
            review = reviews.get(session["id"])
            if review and review.get("action") == "ignore":
                continue
            if task.get("project_id") and session.get("project_id") and session.get("project_id") != task.get("project_id"):
                continue
            for candidate in self.candidate_links(session, [task]):
                ranked.append({"session": session, **candidate, "review_action": review.get("action") if review else None})
        ranked.sort(key=lambda item: item["confidence"], reverse=True)
        page_size = max(1, min(limit, 100))
        items = ranked[offset:offset + page_size]
        has_more = offset + page_size < len(ranked)
        next_cursor = self.store._encode_cursor({"kind": "task-candidates", "task_id": task_id, "offset": offset + page_size}) if has_more else None
        return {"items": items, "next_cursor": next_cursor, "has_more": has_more, "warnings": [], "scanned_sessions": len(scanned)}

    def review_candidate(self, task_id: str, session_id: str, action: str) -> dict[str, Any]:
        if action == "link":
            existing_link = self.store.get_task_session_link(task_id, session_id)
            self.store.link_task_session(task_id, session_id, "participant", 1.0)
            link_id = None if existing_link else (self.store.get_task_session_link(task_id, session_id) or {}).get("id")
            return self.store.set_task_candidate_review(task_id, session_id, "link", link_id=link_id)
        if action == "ignore":
            return self.store.set_task_candidate_review(task_id, session_id, "ignore")
        if action == "reset":
            previous = self.store.task_candidate_reviews(task_id).get(session_id)
            review = self.store.set_task_candidate_review(task_id, session_id, "reset")
            # Reset only removes the participant edge created by this review
            # flow. Links that came from explicit amh-task markers or manual
            # task editing are deliberately preserved.
            if previous and previous.get("action") == "link" and previous.get("link_id"):
                self.store.delete_task_session_link_by_id(str(previous["link_id"]))
            return review
        raise ValueError("action must be link, ignore or reset")

    def link_confirmed(self, task_id: str, session_id: str, confidence: float = 1.0) -> None:
        self.store.link_task_session(task_id, session_id, "participant", confidence)
