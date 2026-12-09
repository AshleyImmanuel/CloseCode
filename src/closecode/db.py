"""SQLite (WAL + FTS5) persistence layer for CloseCode."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from closecode.config import redact_secrets


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    root_path TEXT NOT NULL UNIQUE,
    is_git INTEGER NOT NULL DEFAULT 0,
    goals_json TEXT NOT NULL DEFAULT '[]',
    policy_path TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    adapter_type TEXT NOT NULL,
    binary_path TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'generalist',
    status TEXT NOT NULL DEFAULT 'idle',
    cooldown_until TEXT,
    max_concurrency INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    adapter_type TEXT NOT NULL,
    isolation_mode TEXT NOT NULL,
    workdir TEXT NOT NULL,
    worktree_path TEXT,
    branch_name TEXT,
    status TEXT NOT NULL,
    pid INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    topology TEXT NOT NULL DEFAULT 'solo',
    isolation_mode TEXT NOT NULL DEFAULT 'worktree',
    worktree_path TEXT,
    branch_name TEXT,
    status TEXT NOT NULL DEFAULT 'backlog',
    assigned_agent_id TEXT,
    critique_round INTEGER NOT NULL DEFAULT 0,
    max_rounds INTEGER NOT NULL DEFAULT 3,
    budget_turns INTEGER NOT NULL DEFAULT 20,
    used_turns INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_dependencies (
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    depends_on_task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    PRIMARY KEY (task_id, depends_on_task_id)
);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id TEXT,
    from_agent TEXT NOT NULL,
    to_agent TEXT,
    kind TEXT NOT NULL DEFAULT 'note',
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    session_id TEXT,
    action_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS usage_ledger (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    task_id TEXT,
    agent_id TEXT NOT NULL,
    turns INTEGER NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    est_input_tokens INTEGER NOT NULL DEFAULT 0,
    est_output_tokens INTEGER NOT NULL DEFAULT 0,
    saved_tokens INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_entries (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    project_id TEXT,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    body_compressed TEXT NOT NULL,
    source_task_id TEXT,
    created_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
    entry_id UNINDEXED,
    title,
    body_compressed
);

CREATE TABLE IF NOT EXISTS skills (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    body_compressed TEXT NOT NULL,
    file_path TEXT NOT NULL,
    verified_count INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS skills_fts USING fts5(
    skill_id UNINDEXED,
    title,
    body_compressed
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id TEXT PRIMARY KEY,
    project_id TEXT,
    session_id TEXT,
    actor TEXT NOT NULL,
    event_type TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class Database:
    """Thread-safe local SQLite (WAL + FTS5) repository."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_db()

    def _init_db(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=5000;")
            self._conn.executescript(_SCHEMA_SQL)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def journal_mode(self) -> str:
        with self._lock:
            row = self._conn.execute("PRAGMA journal_mode;").fetchone()
            return str(row[0]).lower() if row else ""

    # --- Projects ---

    def add_project(
        self,
        name: str,
        root_path: str | Path,
        is_git: bool,
        goals: list[str] | None = None,
        policy_path: str | None = None,
    ) -> dict[str, Any]:
        resolved = str(Path(root_path).resolve())
        with self.transaction() as conn:
            existing = conn.execute("SELECT * FROM projects WHERE root_path = ?", (resolved,)).fetchone()
            if existing:
                return self._row_to_project(existing)
            project_id = f"proj_{uuid.uuid4().hex[:10]}"
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO projects (id, name, root_path, is_git, goals_json, policy_path, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (project_id, name, resolved, int(is_git), json.dumps(goals or []), policy_path, now),
            )
            row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            return self._row_to_project(row)

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
            return self._row_to_project(row) if row else None

    def list_projects(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM projects ORDER BY created_at DESC").fetchall()
            return [self._row_to_project(r) for r in rows]

    @staticmethod
    def _row_to_project(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "root_path": row["root_path"],
            "is_git": bool(row["is_git"]),
            "goals": json.loads(row["goals_json"]),
            "policy_path": row["policy_path"],
            "created_at": row["created_at"],
        }

    # --- Sessions ---

    def create_session(
        self,
        session_id: str,
        project_id: str,
        agent_id: str,
        adapter_type: str,
        isolation_mode: str,
        workdir: str,
        worktree_path: str | None = None,
        branch_name: str | None = None,
        status: str = "working",
        pid: int | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    id, project_id, agent_id, adapter_type, isolation_mode,
                    workdir, worktree_path, branch_name, status, pid, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    project_id,
                    agent_id,
                    adapter_type,
                    isolation_mode,
                    workdir,
                    worktree_path,
                    branch_name,
                    status,
                    pid,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return dict(row)

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return dict(row) if row else None

    def list_sessions(self, project_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if project_id:
                rows = self._conn.execute(
                    "SELECT * FROM sessions WHERE project_id = ? ORDER BY created_at DESC",
                    (project_id,),
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM sessions ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    def update_session_status(self, session_id: str, status: str, pid: int | None = None) -> dict[str, Any] | None:
        now = _utc_now()
        with self.transaction() as conn:
            if pid is not None:
                conn.execute(
                    "UPDATE sessions SET status = ?, pid = ?, updated_at = ? WHERE id = ?",
                    (status, pid, now, session_id),
                )
            else:
                conn.execute(
                    "UPDATE sessions SET status = ?, updated_at = ? WHERE id = ?",
                    (status, now, session_id),
                )
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
            return dict(row) if row else None

    # --- Approvals ---

    def create_approval(
        self,
        project_id: str,
        session_id: str | None,
        action_type: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        approval_id = f"appr_{uuid.uuid4().hex[:10]}"
        now = _utc_now()
        safe_payload = redact_secrets(json.dumps(payload))
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO approvals (id, project_id, session_id, action_type, payload_json, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """,
                (approval_id, project_id, session_id, action_type, safe_payload, now),
            )
            row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
            return self._row_to_approval(row)

    def list_approvals(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM approvals WHERE status = ? ORDER BY created_at DESC",
                    (status,),
                ).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM approvals ORDER BY created_at DESC").fetchall()
            return [self._row_to_approval(r) for r in rows]

    def decide_approval(self, approval_id: str, decision: str) -> dict[str, Any] | None:
        if decision not in ("approved", "denied"):
            raise ValueError("decision must be 'approved' or 'denied'")
        now = _utc_now()
        with self.transaction() as conn:
            conn.execute(
                "UPDATE approvals SET status = ?, decided_at = ? WHERE id = ? AND status = 'pending'",
                (decision, now, approval_id),
            )
            row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
            return self._row_to_approval(row) if row else None

    @staticmethod
    def _row_to_approval(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "session_id": row["session_id"],
            "action_type": row["action_type"],
            "payload": json.loads(row["payload_json"]),
            "status": row["status"],
            "created_at": row["created_at"],
            "decided_at": row["decided_at"],
        }

    # --- Audit Logs ---

    def append_audit(
        self,
        actor: str,
        event_type: str,
        detail: dict[str, Any],
        project_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        audit_id = f"aud_{uuid.uuid4().hex[:10]}"
        now = _utc_now()
        safe_detail = redact_secrets(json.dumps(detail))
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (id, project_id, session_id, actor, event_type, detail_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (audit_id, project_id, session_id, actor, event_type, safe_detail, now),
            )
            row = conn.execute("SELECT * FROM audit_logs WHERE id = ?", (audit_id,)).fetchone()
            return {
                "id": row["id"],
                "project_id": row["project_id"],
                "session_id": row["session_id"],
                "actor": row["actor"],
                "event_type": row["event_type"],
                "detail": json.loads(row["detail_json"]),
                "created_at": row["created_at"],
            }

    def list_audit(self, project_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            if project_id:
                rows = self._conn.execute(
                    "SELECT * FROM audit_logs WHERE project_id = ? ORDER BY created_at DESC LIMIT ?",
                    (project_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                {
                    "id": r["id"],
                    "project_id": r["project_id"],
                    "session_id": r["session_id"],
                    "actor": r["actor"],
                    "event_type": r["event_type"],
                    "detail": json.loads(r["detail_json"]),
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
