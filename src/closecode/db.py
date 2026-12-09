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

    # --- Tasks & Dependency DAG ---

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
        task_id = f"task_{uuid.uuid4().hex[:10]}"
        now = _utc_now()
        deps = list(dict.fromkeys(depends_on or []))
        initial_status = "backlog" if deps else "ready"
        safe_desc = redact_secrets(description)
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    id, project_id, title, description, topology, isolation_mode,
                    status, assigned_agent_id, critique_round, max_rounds,
                    budget_turns, used_turns, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, 0, ?, ?)
                """,
                (
                    task_id,
                    project_id,
                    title,
                    safe_desc,
                    topology,
                    isolation_mode,
                    initial_status,
                    assigned_agent_id,
                    max_rounds,
                    budget_turns,
                    now,
                    now,
                ),
            )
            for dep_id in deps:
                if dep_id == task_id:
                    raise ValueError("Task cannot depend on itself")
                conn.execute(
                    "INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (?, ?)",
                    (task_id, dep_id),
                )
            if deps and self._all_deps_done(conn, task_id):
                conn.execute("UPDATE tasks SET status = 'ready' WHERE id = ?", (task_id,))
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return self._row_to_task(conn, row)

    def add_task_dependency(self, task_id: str, depends_on_task_id: str) -> None:
        if task_id == depends_on_task_id:
            raise ValueError("Task cannot depend on itself")
        with self.transaction() as conn:
            # Cycle check: if task_id is reachable by walking dependencies starting from depends_on_task_id
            stack = [depends_on_task_id]
            visited: set[str] = set()
            while stack:
                cur = stack.pop()
                if cur == task_id:
                    raise ValueError("Cyclic task dependency detected")
                if cur in visited:
                    continue
                visited.add(cur)
                rows = conn.execute(
                    "SELECT depends_on_task_id FROM task_dependencies WHERE task_id = ?",
                    (cur,),
                ).fetchall()
                stack.extend(r["depends_on_task_id"] for r in rows)
            conn.execute(
                "INSERT OR IGNORE INTO task_dependencies (task_id, depends_on_task_id) VALUES (?, ?)",
                (task_id, depends_on_task_id),
            )
            if not self._all_deps_done(conn, task_id):
                conn.execute(
                    "UPDATE tasks SET status = 'backlog', updated_at = ? WHERE id = ? AND status = 'ready'",
                    (_utc_now(), task_id),
                )

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return self._row_to_task(self._conn, row) if row else None

    def list_tasks(self, project_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if project_id:
                clauses.append("project_id = ?")
                params.append(project_id)
            if status:
                clauses.append("status = ?")
                params.append(status)
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            rows = self._conn.execute(
                f"SELECT * FROM tasks {where} ORDER BY created_at ASC",
                tuple(params),
            ).fetchall()
            return [self._row_to_task(self._conn, r) for r in rows]

    def update_task(
        self,
        task_id: str,
        *,
        status: str | None = None,
        assigned_agent_id: str | None = None,
        worktree_path: str | None = None,
        branch_name: str | None = None,
        critique_round: int | None = None,
        used_turns: int | None = None,
    ) -> dict[str, Any] | None:
        updates: list[str] = ["updated_at = ?"]
        params: list[Any] = [_utc_now()]
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if assigned_agent_id is not None:
            updates.append("assigned_agent_id = ?")
            params.append(assigned_agent_id)
        if worktree_path is not None:
            updates.append("worktree_path = ?")
            params.append(worktree_path)
        if branch_name is not None:
            updates.append("branch_name = ?")
            params.append(branch_name)
        if critique_round is not None:
            updates.append("critique_round = ?")
            params.append(critique_round)
        if used_turns is not None:
            updates.append("used_turns = ?")
            params.append(used_turns)
        params.append(task_id)
        with self.transaction() as conn:
            conn.execute(f"UPDATE tasks SET {', '.join(updates)} WHERE id = ?", tuple(params))
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return self._row_to_task(conn, row) if row else None

    def unlock_ready_dependents(self, completed_task_id: str) -> list[dict[str, Any]]:
        unlocked: list[dict[str, Any]] = []
        now = _utc_now()
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT task_id FROM task_dependencies WHERE depends_on_task_id = ?",
                (completed_task_id,),
            ).fetchall()
            for r in rows:
                dep_task_id = r["task_id"]
                task_row = conn.execute("SELECT * FROM tasks WHERE id = ?", (dep_task_id,)).fetchone()
                if task_row and task_row["status"] == "backlog" and self._all_deps_done(conn, dep_task_id):
                    conn.execute(
                        "UPDATE tasks SET status = 'ready', updated_at = ? WHERE id = ?",
                        (now, dep_task_id),
                    )
                    updated = conn.execute("SELECT * FROM tasks WHERE id = ?", (dep_task_id,)).fetchone()
                    if updated:
                        unlocked.append(self._row_to_task(conn, updated))
        return unlocked

    @staticmethod
    def _all_deps_done(conn: sqlite3.Connection, task_id: str) -> bool:
        pending = conn.execute(
            """
            SELECT COUNT(*) FROM task_dependencies td
            JOIN tasks t ON t.id = td.depends_on_task_id
            WHERE td.task_id = ? AND t.status != 'done'
            """,
            (task_id,),
        ).fetchone()
        return int(pending[0]) == 0 if pending else True

    @staticmethod
    def _row_to_task(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        deps = conn.execute(
            "SELECT depends_on_task_id FROM task_dependencies WHERE task_id = ?",
            (row["id"],),
        ).fetchall()
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "title": row["title"],
            "description": row["description"],
            "topology": row["topology"],
            "isolation_mode": row["isolation_mode"],
            "worktree_path": row["worktree_path"],
            "branch_name": row["branch_name"],
            "status": row["status"],
            "assigned_agent_id": row["assigned_agent_id"],
            "critique_round": row["critique_round"],
            "max_rounds": row["max_rounds"],
            "budget_turns": row["budget_turns"],
            "used_turns": row["used_turns"],
            "depends_on": [d["depends_on_task_id"] for d in deps],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    # --- Inter-Agent Messages ---

    def post_message(
        self,
        project_id: str,
        from_agent: str,
        body: str,
        task_id: str | None = None,
        to_agent: str | None = None,
        kind: str = "note",
    ) -> dict[str, Any]:
        msg_id = f"msg_{uuid.uuid4().hex[:10]}"
        now = _utc_now()
        safe_body = redact_secrets(body)
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO messages (id, project_id, task_id, from_agent, to_agent, kind, body, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (msg_id, project_id, task_id, from_agent, to_agent, kind, safe_body, now),
            )
            row = conn.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()
            return dict(row)

    def list_messages(
        self,
        project_id: str | None = None,
        task_id: str | None = None,
        to_agent: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if project_id:
                clauses.append("project_id = ?")
                params.append(project_id)
            if task_id:
                clauses.append("task_id = ?")
                params.append(task_id)
            if to_agent:
                clauses.append("(to_agent = ? OR to_agent IS NULL)")
                params.append(to_agent)
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            params.append(limit)
            rows = self._conn.execute(
                f"SELECT * FROM messages {where} ORDER BY created_at DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    # --- Agents & Cooldowns ---

    def upsert_agent(
        self,
        agent_id: str,
        adapter_type: str,
        binary_path: str,
        role: str = "generalist",
        status: str = "idle",
        cooldown_until: str | None = None,
        max_concurrency: int = 3,
    ) -> dict[str, Any]:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO agents (id, adapter_type, binary_path, role, status, cooldown_until, max_concurrency)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    adapter_type = excluded.adapter_type,
                    binary_path = excluded.binary_path,
                    role = excluded.role,
                    status = excluded.status,
                    cooldown_until = excluded.cooldown_until,
                    max_concurrency = excluded.max_concurrency
                """,
                (agent_id, adapter_type, binary_path, role, status, cooldown_until, max_concurrency),
            )
            row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
            return dict(row)

    def get_agent(self, agent_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
            return dict(row) if row else None

    def list_agents(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM agents ORDER BY id ASC").fetchall()
            return [dict(r) for r in rows]

    def set_agent_cooldown(self, agent_id: str, cooldown_until: str | None, status: str = "rate_limited") -> dict[str, Any] | None:
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO agents (id, adapter_type, binary_path, role, status, cooldown_until, max_concurrency)
                VALUES (?, ?, ?, 'generalist', ?, ?, 3)
                ON CONFLICT(id) DO UPDATE SET status = excluded.status, cooldown_until = excluded.cooldown_until
                """,
                (agent_id, agent_id, agent_id, status if cooldown_until else "idle", cooldown_until),
            )
            row = conn.execute("SELECT * FROM agents WHERE id = ?", (agent_id,)).fetchone()
            return dict(row) if row else None

    # --- Usage Ledger & Task Turns ---

    def increment_task_turns(self, task_id: str, turns: int = 1) -> dict[str, Any] | None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE tasks SET used_turns = used_turns + ?, updated_at = ? WHERE id = ?",
                (turns, _utc_now(), task_id),
            )
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            return self._row_to_task(conn, row) if row else None

    def record_usage(
        self,
        project_id: str,
        agent_id: str,
        turns: int = 1,
        duration_ms: int = 0,
        est_input_tokens: int = 0,
        est_output_tokens: int = 0,
        saved_tokens: int = 0,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        entry_id = f"use_{uuid.uuid4().hex[:10]}"
        now = _utc_now()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO usage_ledger (
                    id, project_id, task_id, agent_id, turns, duration_ms,
                    est_input_tokens, est_output_tokens, saved_tokens, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry_id,
                    project_id,
                    task_id,
                    agent_id,
                    turns,
                    duration_ms,
                    est_input_tokens,
                    est_output_tokens,
                    saved_tokens,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM usage_ledger WHERE id = ?", (entry_id,)).fetchone()
            return dict(row)

    def summarize_usage(self, project_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            where = "WHERE project_id = ?" if project_id else ""
            params: tuple[Any, ...] = (project_id,) if project_id else ()
            totals = self._conn.execute(
                f"""
                SELECT
                    COALESCE(SUM(turns), 0) AS turns,
                    COALESCE(SUM(duration_ms), 0) AS duration_ms,
                    COALESCE(SUM(est_input_tokens), 0) AS est_input_tokens,
                    COALESCE(SUM(est_output_tokens), 0) AS est_output_tokens,
                    COALESCE(SUM(saved_tokens), 0) AS saved_tokens
                FROM usage_ledger {where}
                """,
                params,
            ).fetchone()
            by_agent = self._conn.execute(
                f"""
                SELECT
                    agent_id,
                    COALESCE(SUM(turns), 0) AS turns,
                    COALESCE(SUM(est_input_tokens), 0) AS est_input_tokens,
                    COALESCE(SUM(est_output_tokens), 0) AS est_output_tokens,
                    COALESCE(SUM(saved_tokens), 0) AS saved_tokens
                FROM usage_ledger {where}
                GROUP BY agent_id
                ORDER BY turns DESC
                """,
                params,
            ).fetchall()
            by_project = self._conn.execute(
                f"""
                SELECT
                    project_id,
                    COALESCE(SUM(turns), 0) AS turns,
                    COALESCE(SUM(est_input_tokens), 0) AS est_input_tokens,
                    COALESCE(SUM(est_output_tokens), 0) AS est_output_tokens,
                    COALESCE(SUM(saved_tokens), 0) AS saved_tokens
                FROM usage_ledger {where}
                GROUP BY project_id
                ORDER BY turns DESC
                """,
                params,
            ).fetchall()
            return {
                "totals": dict(totals) if totals else {},
                "by_agent": [dict(r) for r in by_agent],
                "by_project": [dict(r) for r in by_project],
            }

    # --- Hermes 2-Tier Memory & Distilled Skills (FTS5) ---

    @staticmethod
    def _build_fts_query(raw: str) -> str:
        tokens = ["".join(ch for ch in tok if ch.isalnum() or ch == "_") for tok in raw.split()]
        terms = [f'"{t}"*' for t in tokens if t]
        return " OR ".join(terms)

    def add_memory_entry(
        self,
        scope: str,
        kind: str,
        title: str,
        body_compressed: str,
        project_id: str | None = None,
        source_task_id: str | None = None,
    ) -> dict[str, Any]:
        entry_id = f"mem_{uuid.uuid4().hex[:10]}"
        now = _utc_now()
        safe_title = redact_secrets(title)
        safe_body = redact_secrets(body_compressed)
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO memory_entries (id, scope, project_id, kind, title, body_compressed, source_task_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (entry_id, scope, project_id, kind, safe_title, safe_body, source_task_id, now),
            )
            conn.execute(
                "INSERT INTO memory_fts (entry_id, title, body_compressed) VALUES (?, ?, ?)",
                (entry_id, safe_title, safe_body),
            )
            row = conn.execute("SELECT * FROM memory_entries WHERE id = ?", (entry_id,)).fetchone()
            return dict(row)

    def search_memory(
        self,
        query: str = "",
        scope: str | None = None,
        project_id: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        with self._lock:
            fts_query = self._build_fts_query(query)
            clauses: list[str] = []
            params: list[Any] = []
            if scope:
                clauses.append("m.scope = ?")
                params.append(scope)
            if project_id:
                clauses.append("(m.project_id = ? OR m.scope = 'global')")
                params.append(project_id)

            if fts_query:
                clauses.append("memory_fts MATCH ?")
                params.append(fts_query)
                where = "WHERE " + " AND ".join(clauses)
                params.append(limit)
                rows = self._conn.execute(
                    f"""
                    SELECT m.* FROM memory_entries m
                    JOIN memory_fts ON memory_fts.entry_id = m.id
                    {where}
                    ORDER BY bm25(memory_fts), m.created_at DESC
                    LIMIT ?
                    """,
                    tuple(params),
                ).fetchall()
            else:
                where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
                params.append(limit)
                rows = self._conn.execute(
                    f"SELECT m.* FROM memory_entries m {where} ORDER BY m.created_at DESC LIMIT ?",
                    tuple(params),
                ).fetchall()
            return [dict(r) for r in rows]

    def upsert_skill(
        self,
        slug: str,
        title: str,
        body_compressed: str,
        file_path: str,
    ) -> dict[str, Any]:
        now = _utc_now()
        safe_title = redact_secrets(title)
        safe_body = redact_secrets(body_compressed)
        with self.transaction() as conn:
            existing = conn.execute("SELECT * FROM skills WHERE slug = ?", (slug,)).fetchone()
            if existing:
                skill_id = existing["id"]
                conn.execute(
                    """
                    UPDATE skills
                    SET title = ?, body_compressed = ?, file_path = ?, verified_count = verified_count + 1, updated_at = ?
                    WHERE id = ?
                    """,
                    (safe_title, safe_body, file_path, now, skill_id),
                )
                conn.execute("DELETE FROM skills_fts WHERE skill_id = ?", (skill_id,))
            else:
                skill_id = f"skl_{uuid.uuid4().hex[:10]}"
                conn.execute(
                    """
                    INSERT INTO skills (id, slug, title, body_compressed, file_path, verified_count, updated_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                    """,
                    (skill_id, slug, safe_title, safe_body, file_path, now),
                )
            conn.execute(
                "INSERT INTO skills_fts (skill_id, title, body_compressed) VALUES (?, ?, ?)",
                (skill_id, safe_title, safe_body),
            )
            row = conn.execute("SELECT * FROM skills WHERE id = ?", (skill_id,)).fetchone()
            return dict(row)

    def search_skills(self, query: str = "", limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            fts_query = self._build_fts_query(query)
            if fts_query:
                rows = self._conn.execute(
                    """
                    SELECT s.* FROM skills s
                    JOIN skills_fts ON skills_fts.skill_id = s.id
                    WHERE skills_fts MATCH ?
                    ORDER BY bm25(skills_fts), s.verified_count DESC
                    LIMIT ?
                    """,
                    (fts_query, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM skills ORDER BY verified_count DESC, updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def portfolio_rollup(self) -> list[dict[str, Any]]:
        """Return multi-project ERP summary across all registered projects."""
        with self._lock:
            projects = self.list_projects()
            rollup: list[dict[str, Any]] = []
            for proj in projects:
                pid = proj["id"]
                sessions = self._conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM sessions WHERE project_id = ? GROUP BY status",
                    (pid,),
                ).fetchall()
                sess_counts = {r["status"]: r["cnt"] for r in sessions}
                tasks = self._conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM tasks WHERE project_id = ? GROUP BY status",
                    (pid,),
                ).fetchall()
                task_counts = {r["status"]: r["cnt"] for r in tasks}
                usage = self._conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(turns), 0) AS turns,
                        COALESCE(SUM(est_input_tokens), 0) AS est_input_tokens,
                        COALESCE(SUM(saved_tokens), 0) AS saved_tokens
                    FROM usage_ledger WHERE project_id = ?
                    """,
                    (pid,),
                ).fetchone()
                mem_count = self._conn.execute(
                    "SELECT COUNT(*) FROM memory_entries WHERE project_id = ?",
                    (pid,),
                ).fetchone()[0]
                rollup.append(
                    {
                        "project": proj,
                        "active_sessions": sess_counts.get("working", 0) + sess_counts.get("waiting_approval", 0),
                        "session_counts": sess_counts,
                        "task_counts": task_counts,
                        "usage": dict(usage) if usage else {"turns": 0, "est_input_tokens": 0, "saved_tokens": 0},
                        "memory_count": int(mem_count),
                    }
                )
            return rollup
