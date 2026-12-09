"""Hybrid workflow engine: Kanban/DAG scheduling, peer critique loop, heartbeats, and portfolio concurrency."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from closecode.db import Database
from closecode.optimizer.caveman import CompressionStats, caveman_compress

if TYPE_CHECKING:
    from closecode.memory import MemoryService


@dataclass(slots=True)
class ConcurrencyConfig:
    """Global and per-CLI concurrency caps across simultaneous projects."""

    max_global_active: int = 6
    max_per_adapter: int = 3


class WorkflowEngine:
    """Coordinates multi-agent collaboration across single and multiple projects."""

    def __init__(
        self,
        db: Database,
        concurrency: ConcurrencyConfig | None = None,
        event_sink: Callable[[dict[str, Any]], None] | None = None,
        memory_service: "MemoryService | None" = None,
    ) -> None:
        self.db = db
        self.concurrency = concurrency or ConcurrencyConfig()
        self._event_sink = event_sink
        self.memory_service = memory_service

    def _emit(self, event: dict[str, Any]) -> None:
        if self._event_sink is not None:
            self._event_sink(event)

    def read_board(self, project_id: str) -> dict[str, Any]:
        """Return project metadata, Kanban tasks grouped by status, and recent messages."""
        project = self.db.get_project(project_id)
        if project is None:
            raise KeyError(f"Unknown project: {project_id}")
        tasks = self.db.list_tasks(project_id=project_id)
        messages = self.db.list_messages(project_id=project_id, limit=50)
        return {
            "project": project,
            "tasks": tasks,
            "messages": messages,
        }

    def create_task(
        self,
        project_id: str,
        title: str,
        description: str = "",
        topology: str = "critique",
        isolation_mode: str = "worktree",
        assigned_agent_id: str | None = None,
        max_rounds: int = 3,
        budget_turns: int = 20,
        depends_on: list[str] | None = None,
    ) -> dict[str, Any]:
        if self.db.get_project(project_id) is None:
            raise KeyError(f"Unknown project: {project_id}")
        task = self.db.create_task(
            project_id=project_id,
            title=title,
            description=description,
            topology=topology,
            isolation_mode=isolation_mode,
            assigned_agent_id=assigned_agent_id,
            max_rounds=max_rounds,
            budget_turns=budget_turns,
            depends_on=depends_on,
        )
        self._emit({"type": "task_updated", "task": task})
        return task

    def claim_task(self, task_id: str, agent_id: str) -> dict[str, Any]:
        """Claim a ready task for agent_id if dependencies are satisfied."""
        task = self.db.get_task(task_id)
        if task is None:
            raise KeyError(f"Unknown task: {task_id}")
        if task["status"] not in ("ready", "in_progress"):
            raise ValueError(f"Task {task_id} is '{task['status']}' and cannot be claimed")
        updated = self.db.update_task(task_id, status="in_progress", assigned_agent_id=agent_id)
        assert updated is not None
        self.db.append_audit(
            actor=agent_id,
            event_type="task_claimed",
            detail={"task_id": task_id, "title": updated["title"]},
            project_id=updated["project_id"],
        )
        self._emit({"type": "task_updated", "task": updated})
        return updated

    def post_message(
        self,
        project_id: str,
        from_agent: str,
        body: str,
        task_id: str | None = None,
        to_agent: str | None = None,
        kind: str = "note",
    ) -> dict[str, Any]:
        if self.db.get_project(project_id) is None:
            raise KeyError(f"Unknown project: {project_id}")
        msg = self.db.post_message(
            project_id=project_id,
            from_agent=from_agent,
            body=body,
            task_id=task_id,
            to_agent=to_agent,
            kind=kind,
        )
        self._emit({"type": "message_posted", "message": msg})
        return msg

    def request_critique(
        self,
        task_id: str,
        from_agent: str,
        reviewer_role: str,
        summary: str,
    ) -> dict[str, Any]:
        """Submit task work for peer critique (or complete immediately in solo topology)."""
        task = self.db.get_task(task_id)
        if task is None:
            raise KeyError(f"Unknown task: {task_id}")

        if task["topology"] == "solo":
            return self._complete_task(task, actor=from_agent, note=summary)

        updated = self.db.update_task(task_id, status="critique")
        assert updated is not None
        msg = self.db.post_message(
            project_id=task["project_id"],
            task_id=task_id,
            from_agent=from_agent,
            to_agent=reviewer_role,
            kind="critique_request",
            body=f"@{reviewer_role} please critique: {summary}",
        )
        self._emit({"type": "message_posted", "message": msg})
        self._emit({"type": "task_updated", "task": updated})
        return updated

    def submit_critique(
        self,
        task_id: str,
        reviewer_agent: str,
        verdict: str,
        comments: str,
        require_human_merge: bool = False,
    ) -> dict[str, Any]:
        """Record peer critique verdict: 'approve' or 'request_changes'."""
        if verdict not in ("approve", "request_changes"):
            raise ValueError("verdict must be 'approve' or 'request_changes'")
        task = self.db.get_task(task_id)
        if task is None:
            raise KeyError(f"Unknown task: {task_id}")

        builder = task["assigned_agent_id"] or "builder"
        msg = self.db.post_message(
            project_id=task["project_id"],
            task_id=task_id,
            from_agent=reviewer_agent,
            to_agent=builder,
            kind="critique",
            body=f"@{builder} [{verdict}] {comments}",
        )
        self._emit({"type": "message_posted", "message": msg})

        if verdict == "approve":
            if require_human_merge:
                updated = self.db.update_task(task_id, status="waiting_approval")
                assert updated is not None
                appr = self.db.create_approval(
                    project_id=task["project_id"],
                    session_id=None,
                    action_type="merge_task",
                    payload={"task_id": task_id, "title": task["title"], "reviewer": reviewer_agent},
                )
                self._emit({"type": "approval_created", "approval": appr})
                self._emit({"type": "task_updated", "task": updated})
                return updated
            return self._complete_task(task, actor=reviewer_agent, note=comments)

        next_round = int(task["critique_round"]) + 1
        if next_round >= int(task["max_rounds"]):
            updated = self.db.update_task(task_id, status="waiting_approval", critique_round=next_round)
            assert updated is not None
            appr = self.db.create_approval(
                project_id=task["project_id"],
                session_id=None,
                action_type="critique_escalation",
                payload={
                    "task_id": task_id,
                    "title": task["title"],
                    "rounds": next_round,
                    "last_critique": comments,
                },
            )
            self._emit({"type": "approval_created", "approval": appr})
            self._emit({"type": "task_updated", "task": updated})
            return updated

        updated = self.db.update_task(task_id, status="ready", critique_round=next_round)
        assert updated is not None
        self._emit({"type": "task_updated", "task": updated})
        return updated

    def _complete_task(self, task: dict[str, Any], actor: str, note: str) -> dict[str, Any]:
        updated = self.db.update_task(task["id"], status="done")
        assert updated is not None
        unlocked = self.db.unlock_ready_dependents(task["id"])
        self.db.append_audit(
            actor=actor,
            event_type="task_completed",
            detail={"task_id": task["id"], "note": note, "unlocked": [t["id"] for t in unlocked]},
            project_id=task["project_id"],
        )
        self._emit({"type": "task_updated", "task": updated})
        for t in unlocked:
            self._emit({"type": "task_updated", "task": t})
        return updated

    def can_schedule(self, adapter_type: str) -> tuple[bool, str]:
        """Check global and per-adapter concurrency caps across all active projects."""
        active = [s for s in self.db.list_sessions() if s["status"] in ("working", "waiting_approval")]
        if len(active) >= self.concurrency.max_global_active:
            return False, f"Global concurrency cap reached ({len(active)}/{self.concurrency.max_global_active})"
        adapter_active = [s for s in active if s["adapter_type"] == adapter_type]
        if len(adapter_active) >= self.concurrency.max_per_adapter:
            return False, f"Per-CLI cap reached for {adapter_type} ({len(adapter_active)}/{self.concurrency.max_per_adapter})"
        return True, "ok"

    def build_heartbeat_payload(
        self,
        project_id: str,
        agent_role: str,
        task_id: str | None = None,
        compress: bool = True,
    ) -> tuple[str, CompressionStats]:
        """Build a Paperclip-style heartbeat brief and optionally apply Caveman compression."""
        project = self.db.get_project(project_id)
        if project is None:
            raise KeyError(f"Unknown project: {project_id}")

        tasks = self.db.list_tasks(project_id=project_id)
        focus_task = next((t for t in tasks if t["id"] == task_id), None) if task_id else None
        if focus_task is None:
            focus_task = next(
                (t for t in tasks if t["status"] in ("ready", "critique", "in_progress")),
                None,
            )

        mentions = self.db.list_messages(project_id=project_id, to_agent=agent_role, limit=5)
        lines = [
            f"[CloseCode Heartbeat] Role: {agent_role} | Project: {project['name']} ({project['root_path']})",
        ]
        if project["goals"]:
            lines.append("Goals: " + "; ".join(str(g) for g in project["goals"]))
        if focus_task:
            lines.append(
                f"Focus Task [{focus_task['id']}]: {focus_task['title']} "
                f"(status={focus_task['status']}, topology={focus_task['topology']}, "
                f"round={focus_task['critique_round']}/{focus_task['max_rounds']})"
            )
            if focus_task["description"]:
                lines.append(f"Spec: {focus_task['description']}")
        else:
            lines.append("No ready/critique tasks queued.")

        if mentions:
            lines.append("Recent @mentions:")
            for m in mentions:
                lines.append(f"- {m['from_agent']} ({m['kind']}): {m['body']}")
        if self.memory_service is not None and focus_task:
            recalled = self.memory_service.recall(focus_task["title"], project_id=project_id, limit=2)
            for mem in recalled["memories"]:
                lines.append(f"[Memory] {mem['title']}: {mem['body_compressed'][:180]}")
            for skl in recalled["skills"]:
                lines.append(f"[Skill] {skl['title']}: {skl['body_compressed'][:180]}")
        lines.append(
            "Use CloseCode MCP tools (closecode_read_board, closecode_claim_task, "
            "closecode_request_critique, closecode_submit_critique, closecode_post_message, closecode_search_memory) to coordinate."
        )
        raw = "\n".join(lines)
        stats = caveman_compress(raw)
        return (stats.compressed if compress else raw), stats

    def build_heartbeat_brief(
        self,
        project_id: str,
        agent_role: str,
        task_id: str | None = None,
        compress: bool = True,
    ) -> str:
        """Build a compact Paperclip-style heartbeat prompt for an agent wakeup."""
        brief, _ = self.build_heartbeat_payload(
            project_id=project_id,
            agent_role=agent_role,
            task_id=task_id,
            compress=compress,
        )
        return brief
