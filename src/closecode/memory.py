"""Hermes-inspired 2-tier memory, procedural skill distillation, and crash checkpoints."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from closecode.config import redact_secrets
from closecode.db import Database
from closecode.optimizer.caveman import caveman_compress


def _slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return cleaned[:48] or "skill"


class MemoryService:
    """Manages persistent SQLite+FTS5 memory and auto-distilled reusable skill markdown files."""

    def __init__(self, db: Database, data_dir: Path) -> None:
        self.db = db
        self.data_dir = Path(data_dir)
        self.skills_dir = self.data_dir / "skills"
        self.checkpoints_dir = self.data_dir / "checkpoints"
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.checkpoints_dir.mkdir(parents=True, exist_ok=True)

    def save_memory(
        self,
        title: str,
        body: str,
        scope: str = "project",
        kind: str = "note",
        project_id: str | None = None,
        source_task_id: str | None = None,
    ) -> dict[str, Any]:
        """Compress and persist a Tier-2 memory entry indexed in FTS5."""
        if scope not in ("project", "global"):
            raise ValueError("scope must be 'project' or 'global'")
        comp = caveman_compress(redact_secrets(body))
        return self.db.add_memory_entry(
            scope=scope,
            kind=kind,
            title=title,
            body_compressed=comp.compressed or body,
            project_id=project_id if scope == "project" else None,
            source_task_id=source_task_id,
        )

    def recall(
        self,
        query: str,
        project_id: str | None = None,
        scope: str | None = None,
        limit: int = 5,
    ) -> dict[str, list[dict[str, Any]]]:
        """Search both Tier-2 FTS5 memory entries and distilled procedural skills."""
        memories = self.db.search_memory(query=query, scope=scope, project_id=project_id, limit=limit)
        skills = self.db.search_skills(query=query, limit=limit)
        return {"memories": memories, "skills": skills}

    def distill_task(
        self,
        task_id: str,
        summary: str | None = None,
        distill_skill: bool | None = None,
    ) -> dict[str, Any]:
        """Distill a task's outcome and critique thread into persistent memory and optional reusable skill."""
        task = self.db.get_task(task_id)
        if task is None:
            raise KeyError(f"Unknown task: {task_id}")
        msgs = self.db.list_messages(project_id=task["project_id"], task_id=task_id, limit=25)
        critiques = [m["body"] for m in msgs if m["kind"] in ("critique", "critique_request")]

        raw_parts = [f"Task: {task['title']} ({task['topology']}, status={task['status']})"]
        if summary:
            raw_parts.append(f"Outcome: {summary}")
        if task.get("description"):
            raw_parts.append(f"Spec: {task['description']}")
        if critiques:
            raw_parts.append("Critique lessons:\n" + "\n".join(f"- {c}" for c in critiques))

        mem = self.save_memory(
            title=f"Task outcome: {task['title']}",
            body="\n".join(raw_parts),
            scope="project",
            kind="critique_lesson" if critiques else "decision",
            project_id=task["project_id"],
            source_task_id=task_id,
        )

        should_skill = distill_skill if distill_skill is not None else (bool(critiques) or task["status"] == "done")
        skill: dict[str, Any] | None = None
        if should_skill:
            slug = _slugify(task["title"])
            comp = caveman_compress(redact_secrets("\n".join(raw_parts)))
            skill_file = self.skills_dir / f"{slug}.md"
            skill_md = f"# {task['title']}\n\n{comp.compressed}\n"
            skill_file.write_text(skill_md, encoding="utf-8")
            skill = self.db.upsert_skill(
                slug=slug,
                title=task["title"],
                body_compressed=comp.compressed,
                file_path=str(skill_file),
            )
        return {"memory": mem, "skill": skill}

    def save_checkpoint(self) -> dict[str, Any]:
        """Write an atomic local checkpoint snapshot of portfolio state for crash recovery."""
        payload = {
            "saved_at": datetime.now(timezone.utc).isoformat(),
            "portfolio": self.db.portfolio_rollup(),
            "active_sessions": [s for s in self.db.list_sessions() if s["status"] != "stopped"],
            "open_tasks": [t for t in self.db.list_tasks() if t["status"] != "done"],
            "pending_approvals": self.db.list_approvals(status="pending"),
        }
        target = self.checkpoints_dir / "latest.json"
        tmp = self.checkpoints_dir / "latest.json.tmp"
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(target)
        return payload

    def load_latest_checkpoint(self) -> dict[str, Any] | None:
        """Load latest crash/compaction checkpoint snapshot if present."""
        target = self.checkpoints_dir / "latest.json"
        if not target.exists():
            return None
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None
