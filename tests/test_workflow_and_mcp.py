"""Tests for Milestone 2 DAG unlocking, critique loops, portfolio caps, heartbeats, and MCP tools."""

from pathlib import Path

import pytest

from closecode.db import Database
from closecode.mcp_server import create_mcp_server
from closecode.workflow import ConcurrencyConfig, WorkflowEngine


def test_dag_unlocking_and_cycle_detection(tmp_path: Path) -> None:
    db = Database(tmp_path / "closecode.db")
    engine = WorkflowEngine(db=db)
    try:
        proj = db.add_project("erp", tmp_path / "repo", is_git=False, goals=["Ship M2"])
        t1 = engine.create_task(proj["id"], title="Schema", topology="solo")
        t2 = engine.create_task(proj["id"], title="API", depends_on=[t1["id"]], topology="critique")
        assert t1["status"] == "ready"
        assert t2["status"] == "backlog"

        with pytest.raises(ValueError, match="Cyclic"):
            db.add_task_dependency(t1["id"], t2["id"])

        engine.claim_task(t1["id"], "codex")
        done_t1 = engine.request_critique(t1["id"], from_agent="codex", reviewer_role="claude", summary="Schema done")
        assert done_t1["status"] == "done"

        # Dependent task t2 automatically unlocks to ready
        refreshed_t2 = db.get_task(t2["id"])
        assert refreshed_t2 is not None
        assert refreshed_t2["status"] == "ready"
    finally:
        db.close()


def test_peer_critique_loop_and_escalation_at_max_rounds(tmp_path: Path) -> None:
    db = Database(tmp_path / "closecode.db")
    engine = WorkflowEngine(db=db)
    try:
        proj = db.add_project("app", tmp_path / "repo", is_git=False)
        task = engine.create_task(proj["id"], title="Auth", topology="critique", max_rounds=2)

        engine.claim_task(task["id"], "codex")
        engine.request_critique(task["id"], "codex", "claude", "Initial PR")
        r1 = engine.submit_critique(task["id"], "claude", "request_changes", "Missing token check")
        assert r1["status"] == "ready"
        assert r1["critique_round"] == 1

        engine.claim_task(task["id"], "codex")
        engine.request_critique(task["id"], "codex", "claude", "Added token check")
        r2 = engine.submit_critique(task["id"], "claude", "request_changes", "Still missing Origin check")
        assert r2["status"] == "waiting_approval"
        assert r2["critique_round"] == 2

        approvals = db.list_approvals(status="pending")
        assert len(approvals) == 1
        assert approvals[0]["action_type"] == "critique_escalation"

        brief = engine.build_heartbeat_brief(proj["id"], agent_role="codex", task_id=task["id"])
        assert "Missing token check" in brief
        assert "Auth" in brief
    finally:
        db.close()


def test_portfolio_concurrency_caps_across_projects(tmp_path: Path) -> None:
    db = Database(tmp_path / "closecode.db")
    engine = WorkflowEngine(db=db, concurrency=ConcurrencyConfig(max_global_active=2, max_per_adapter=1))
    try:
        p1 = db.add_project("p1", tmp_path / "p1", is_git=False)
        p2 = db.add_project("p2", tmp_path / "p2", is_git=False)
        db.create_session("s1", p1["id"], "claude", "claude", "shared", str(tmp_path / "p1"), status="working")

        ok_claude, reason_claude = engine.can_schedule("claude")
        assert ok_claude is False
        assert "Per-CLI cap" in reason_claude

        ok_codex, _ = engine.can_schedule("codex")
        assert ok_codex is True

        db.create_session("s2", p2["id"], "codex", "codex", "shared", str(tmp_path / "p2"), status="working")
        ok_agy, reason_global = engine.can_schedule("agy")
        assert ok_agy is False
        assert "Global concurrency cap" in reason_global
    finally:
        db.close()


async def test_mcp_server_exposes_collaboration_tools(tmp_path: Path) -> None:
    db = Database(tmp_path / "closecode.db")
    try:
        proj = db.add_project("mcp_proj", tmp_path / "repo", is_git=False)
        mcp = create_mcp_server(db)
        tools = await mcp.list_tools()
        names = {t.name for t in tools}
        assert {
            "closecode_read_board",
            "closecode_claim_task",
            "closecode_post_message",
            "closecode_request_critique",
            "closecode_submit_critique",
            "closecode_read_messages",
        }.issubset(names)

        # Call tool directly via MCPServer.call_tool
        result = await mcp.call_tool("closecode_read_board", {"project_id": proj["id"]})
        assert result is not None
    finally:
        db.close()
