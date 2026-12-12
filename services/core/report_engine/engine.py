from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from services.core.database.store import SQLiteStore


class ReportEngine:
    def __init__(self, store: SQLiteStore):
        self.store = store

    def daily_report(self, day: str | None = None) -> dict[str, Any]:
        day = day or date.today().isoformat()
        stats = self.store.dashboard_stats()
        usage = self.store.usage_summary(day)
        operations = self.store.operation_summary(day)
        tasks = self.store.list_tasks()
        sessions = self.store.list_sessions(limit=500)
        day_sessions = [session for session in sessions if str(session.get("updated_at", "")).startswith(day)]
        active_agents = sorted({session.get("provider") for session in day_sessions if session.get("provider")})
        duration_seconds = 0.0
        for session in day_sessions:
            try:
                started = datetime.fromisoformat(str(session.get("started_at") or "").replace("Z", "+00:00"))
                updated = datetime.fromisoformat(str(session.get("updated_at") or "").replace("Z", "+00:00"))
                duration_seconds += max(0.0, (updated - started).total_seconds())
            except (TypeError, ValueError):
                continue
        pending_tasks = [task for task in tasks if task.get("status") in {"active", "pending"}]
        completed_tasks = [task for task in tasks if task.get("status") == "completed"]
        markdown = self._markdown(day, active_agents, day_sessions, completed_tasks, pending_tasks, usage, operations)
        return {
            "date": day,
            "active_agents": active_agents,
            "session_count": len(day_sessions),
            "duration_seconds": duration_seconds,
            "completed_tasks": len(completed_tasks),
            "pending_tasks": len(pending_tasks),
            "usage": usage,
            "operations": operations,
            "stats": stats,
            "markdown": markdown,
        }

    def weekly_report(self, end_day: str | None = None) -> dict[str, Any]:
        end = date.fromisoformat(end_day) if end_day else date.today()
        start = end - timedelta(days=6)
        start_text = start.isoformat()
        end_text = end.isoformat()
        usage = self.store.usage_summary(start_day=start_text, end_day=end_text)
        operations = self.store.operation_summary(start_day=start_text, end_day=end_text)
        sessions = [
            session
            for session in self.store.list_sessions(limit=1000)
            if start_text <= str(session.get("updated_at", ""))[:10] <= end_text
        ]
        counts: dict[str, int] = {}
        for session in sessions:
            provider = session.get("provider") or "unknown"
            counts[provider] = counts.get(provider, 0) + 1
        tasks = self.store.list_tasks(limit=500)
        return {
            "start_date": start_text,
            "end_date": end_text,
            "session_count": len(sessions),
            "sessions_by_provider": counts,
            "completed_tasks": len([task for task in tasks if task.get("status") == "completed"]),
            "failed_tasks": len([task for task in tasks if task.get("status") == "failed"]),
            "pending_tasks": len([task for task in tasks if task.get("status") in {"active", "pending"}]),
            "usage": usage,
            "operations": operations,
        }

    def _markdown(
        self,
        day: str,
        active_agents: list[str],
        sessions: list[dict[str, Any]],
        completed_tasks: list[dict[str, Any]],
        pending_tasks: list[dict[str, Any]],
        usage: dict[str, Any],
        operations: dict[str, int],
    ) -> str:
        lines = [
            "# 今日 Agent 工作日报",
            "",
            "## 一、工作概览",
            "",
            f"日期：{day}",
            f"使用 Agent：{len(active_agents)} 个",
            f"Session：{len(sessions)} 个",
            f"完成任务：{len(completed_tasks)} 个",
            f"进行中任务：{len(pending_tasks)} 个",
            "",
            "## 二、重点工作",
            "",
        ]
        if completed_tasks or pending_tasks:
            for index, task in enumerate((completed_tasks + pending_tasks)[:10], start=1):
                lines.append(f"{index}. {task.get('title')}")
                if task.get("objective"):
                    lines.append(f"   {task['objective']}")
        else:
            lines.append("暂无已关联任务。")
        lines.extend(["", "## 三、Agent 使用情况", ""])
        counts: dict[str, int] = {}
        for session in sessions:
            provider = session.get("provider") or "unknown"
            counts[provider] = counts.get(provider, 0) + 1
        if counts:
            for provider, count in sorted(counts.items()):
                lines.append(f"{provider}：{count} 次")
        else:
            lines.append("今日暂无采集到的 Session。")
        totals = usage.get("totals", {})
        lines.extend(
            [
                "",
                "## 四、Token 使用",
                "",
                f"Input Tokens：{totals.get('input_tokens', 0)}",
                f"Output Tokens：{totals.get('output_tokens', 0)}",
                f"Total Tokens：{totals.get('total_tokens', 0)}",
                "",
                "## 五、操作情况",
                "",
                f"工具调用：{operations.get('tool.call', 0) + operations.get('tool.result', 0)}",
                f"命令执行：{operations.get('command.exec', 0)}",
                f"文件读取：{operations.get('file.read', 0)}",
                f"文件修改：{operations.get('file.write', 0)}",
                f"MCP 调用：{operations.get('mcp.call', 0)}",
                f"工具失败：{operations.get('tool.error', 0)}",
                "",
                "## 六、未完成事项",
                "",
            ]
        )
        if pending_tasks:
            for index, task in enumerate(pending_tasks[:10], start=1):
                lines.append(f"{index}. {task.get('title')}")
        else:
            lines.append("暂无。")
        return "\n".join(lines) + "\n"
