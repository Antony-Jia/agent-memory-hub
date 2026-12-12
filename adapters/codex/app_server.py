from __future__ import annotations

import filecmp
import json
import select
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator


class AppServerError(RuntimeError):
    pass


@dataclass
class CodexAppServerClient:
    """Small JSON-RPC 2.0 stdio client for `codex app-server`.

    It is intentionally read-only: only initialization and thread/list/read/pagination
    methods are exposed, never archive/delete/revert/resume mutation methods.
    """

    command: str = "codex"
    timeout: float = 10.0

    def __post_init__(self) -> None:
        self.process: subprocess.Popen[str] | None = None
        self._next_id = 1
        self._lock = threading.Lock()

    def start(self) -> None:
        if self.process and self.process.poll() is None:
            return
        try:
            self.process = subprocess.Popen(
                [self.command, "app-server"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                bufsize=1,
            )
        except FileNotFoundError as exc:
            raise AppServerError("codex executable not found") from exc
        self.call(
            "initialize",
            {
                "clientInfo": {
                    "name": "agent-memory-hub",
                    "title": "Agent Memory Hub",
                    "version": "0.1.0",
                }
            },
            request_id=0,
        )
        self.notify("initialized", {})

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.process = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def call(self, method: str, params: dict[str, Any] | None = None, request_id: int | None = None) -> Any:
        if request_id is None:
            with self._lock:
                request_id = self._next_id
                self._next_id += 1
        self._write({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})
        while True:
            response = self._read()
            if response.get("id") != request_id:
                continue
            if "error" in response:
                raise AppServerError(f"{method}: {response['error']}")
            return response.get("result")

    def list_threads(self, cursor: str | None = None, limit: int = 100) -> dict[str, Any]:
        return self.call("thread/list", {"cursor": cursor, "limit": limit})

    def iter_threads(self, limit: int = 100) -> Iterator[dict[str, Any]]:
        cursor = None
        while True:
            page = self.list_threads(cursor=cursor, limit=limit)
            for item in page.get("data", page.get("threads", page.get("items", []))):
                yield item
            cursor = page.get("nextCursor") or page.get("next_cursor")
            if not cursor:
                break

    def read_thread(self, thread_id: str) -> dict[str, Any]:
        return self.call("thread/read", {"threadId": thread_id})

    def list_turns(self, thread_id: str, cursor: str | None = None, limit: int = 100) -> dict[str, Any]:
        return self.call("thread/turns/list", {"threadId": thread_id, "cursor": cursor, "limit": limit})

    def list_items(self, thread_id: str, cursor: str | None = None, limit: int = 100) -> dict[str, Any]:
        return self.call("thread/items/list", {"threadId": thread_id, "cursor": cursor, "limit": limit})

    def iter_turns(self, thread_id: str, limit: int = 100) -> Iterator[dict[str, Any]]:
        yield from self._iter_pages(lambda cursor: self.list_turns(thread_id, cursor=cursor, limit=limit))

    def iter_items(self, thread_id: str, limit: int = 100) -> Iterator[dict[str, Any]]:
        yield from self._iter_pages(lambda cursor: self.list_items(thread_id, cursor=cursor, limit=limit))

    def list_loaded_threads(self) -> dict[str, Any]:
        return self.call("thread/loaded/list", {})

    def get_thread_goal(self, thread_id: str) -> dict[str, Any]:
        return self.call("thread/goal/get", {"threadId": thread_id})

    def _iter_pages(self, fetch: Any) -> Iterator[dict[str, Any]]:
        cursor = None
        while True:
            page = fetch(cursor)
            for item in page.get("data", page.get("items", page.get("turns", page.get("threads", [])))):
                yield item
            cursor = page.get("nextCursor") or page.get("next_cursor")
            if not cursor:
                break

    def _write(self, message: dict[str, Any]) -> None:
        self.started_check()
        assert self.process and self.process.stdin
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def _read(self) -> dict[str, Any]:
        self.started_check()
        assert self.process and self.process.stdout
        ready, _, _ = select.select([self.process.stdout], [], [], self.timeout)
        if not ready:
            raise AppServerError(f"codex app-server response timed out after {self.timeout}s")
        line = self.process.stdout.readline()
        if not line:
            raise AppServerError("codex app-server closed stdout")
        return json.loads(line)

    def started_check(self) -> None:
        if not self.process or self.process.poll() is not None:
            raise AppServerError("codex app-server is not running")


def default_snapshot_dir() -> Path:
    return Path.home() / "Library" / "Application Support" / "AgentMemoryHub" / "cache" / "codex-app-server"


def thread_id_of(value: dict[str, Any]) -> str | None:
    nested = value.get("thread") if isinstance(value.get("thread"), dict) else value
    for key in ("threadId", "thread_id", "id", "conversation_id"):
        candidate = nested.get(key)
        if candidate:
            return str(candidate)
    return None


def export_app_server_snapshot(
    cache_dir: str | Path,
    *,
    client_factory: Callable[[], CodexAppServerClient] = CodexAppServerClient,
    limit: int = 100,
) -> dict[str, int]:
    """Export read-only App Server history into JSONL snapshots for normal parsing.

    The export is deliberately schema-preserving: unknown protocol fields stay in
    the generated records and can be re-normalized after a Codex protocol upgrade.
    """
    root = Path(cache_dir).expanduser()
    root.mkdir(parents=True, exist_ok=True)
    try:
        root.chmod(0o700)
    except OSError:
        pass
    result = {"threads": 0, "files": 0, "records": 0, "errors": 0}
    client = client_factory()
    try:
        client.start()
        try:
            loaded = client.list_loaded_threads()
        except Exception:
            loaded = {"unavailable": True}
        for thread in client.iter_threads(limit=limit):
            thread_id = thread_id_of(thread)
            if not thread_id:
                result["errors"] += 1
                continue
            records: list[dict[str, Any]] = []
            metadata: dict[str, Any] = {"thread": thread, "loaded": loaded}
            try:
                metadata["read"] = client.read_thread(thread_id)
            except Exception as exc:
                metadata["read_error"] = str(exc)
                result["errors"] += 1
            try:
                metadata["goal"] = client.get_thread_goal(thread_id)
            except Exception as exc:
                metadata["goal_error"] = str(exc)
            records.append({"type": "session_meta", "payload": {"session_meta": metadata}})
            try:
                for turn in client.iter_turns(thread_id, limit=limit):
                    records.append({"type": "event_msg", "payload": {"msg": turn}})
            except Exception:
                result["errors"] += 1
            try:
                for item in client.iter_items(thread_id, limit=limit):
                    records.append({"type": "response_item", "payload": {"item": item}})
            except Exception:
                result["errors"] += 1
            safe_name = "".join(char if char.isalnum() or char in {"-", "_"} else "_" for char in thread_id)
            target = root / f"app-server-{safe_name}.jsonl"
            temporary = target.with_suffix(".tmp")
            with temporary.open("w", encoding="utf-8") as handle:
                for record in records:
                    handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True, default=str) + "\n")
            unchanged = False
            if target.exists():
                try:
                    unchanged = filecmp.cmp(target, temporary, shallow=False)
                except OSError:
                    unchanged = False
            if unchanged:
                temporary.unlink(missing_ok=True)
            else:
                temporary.replace(target)
                try:
                    target.chmod(0o600)
                except OSError:
                    pass
                result["files"] += 1
            result["threads"] += 1
            result["records"] += len(records)
        return result
    finally:
        client.stop()
