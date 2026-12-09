"""Tests for SQLite WAL schema, projects, sessions, approvals, and audit redaction."""

from pathlib import Path

from closecode.db import Database


def test_database_wal_and_project_session_lifecycle(tmp_path: Path) -> None:
    db = Database(tmp_path / "closecode.db")
    try:
        assert db.journal_mode() == "wal"

        proj = db.add_project(name="demo", root_path=tmp_path / "repo", is_git=True, goals=["ship m1"])
        assert proj["id"].startswith("proj_")
        assert len(db.list_projects()) == 1

        # Re-adding same path returns existing record
        proj_again = db.add_project(name="demo2", root_path=tmp_path / "repo", is_git=True)
        assert proj_again["id"] == proj["id"]

        sess = db.create_session(
            session_id="sess_1",
            project_id=proj["id"],
            agent_id="claude",
            adapter_type="claude",
            isolation_mode="worktree",
            workdir=str(tmp_path / "repo"),
            worktree_path=str(tmp_path / "wt"),
            branch_name="closecode/sess_1",
        )
        assert sess["status"] == "working"
        updated = db.update_session_status("sess_1", "idle", pid=9999)
        assert updated is not None
        assert updated["status"] == "idle"
        assert updated["pid"] == 9999

        appr = db.create_approval(
            project_id=proj["id"],
            session_id="sess_1",
            action_type="command",
            payload={"command": "git push origin main", "token": "sk-1234567890abcdef1234"},
        )
        assert appr["status"] == "pending"
        assert "[REDACTED]" in repr(appr["payload"])

        decided = db.decide_approval(appr["id"], "approved")
        assert decided is not None
        assert decided["status"] == "approved"

        audit = db.append_audit(
            actor="policy",
            event_type="approval_granted",
            detail={"secret": "Bearer abcdefghijklmnop"},
            project_id=proj["id"],
            session_id="sess_1",
        )
        assert "[REDACTED]" in repr(audit["detail"])
        assert len(db.list_audit(project_id=proj["id"])) == 1
    finally:
        db.close()
