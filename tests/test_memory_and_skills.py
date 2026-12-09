"""Tests for Hermes 2-tier FTS5 memory, skill distillation, checkpoints, and MCP memory tools."""

from pathlib import Path

from closecode.db import Database
from closecode.mcp_server import create_mcp_server
from closecode.memory import MemoryService
from closecode.workflow import WorkflowEngine


def test_fts5_memory_special_chars_and_skill_distillation(tmp_path: Path) -> None:
    db = Database(tmp_path / "closecode.db")
    mem = MemoryService(db=db, data_dir=tmp_path)
    wf = WorkflowEngine(db=db, memory_service=mem)
    try:
        proj = db.add_project("alpha", tmp_path / "alpha", is_git=False)
        mem.save_memory(
            title="JWT secret redaction rule",
            body="Always keep JWT auth tokens redacted in `.env` files, never disable Origin checks.",
            scope="global",
            kind="convention",
        )
        task = wf.create_task(proj["id"], title="JWT auth middleware", topology="critique")
        wf.claim_task(task["id"], "codex")
        wf.request_critique(task["id"], "codex", "claude", "Added middleware")
        wf.submit_critique(task["id"], "claude", "request_changes", "Missing JWT expiration check")
        wf.claim_task(task["id"], "codex")
        wf.request_critique(task["id"], "codex", "claude", "Added exp check")
        wf.submit_critique(task["id"], "claude", "approve", "All checks pass")

        distilled = mem.distill_task(task["id"], summary="Verified JWT exp validation")
        assert distilled["skill"] is not None
        assert Path(distilled["skill"]["file_path"]).exists()

        # Punctuation in FTS5 query must not raise syntax errors
        recalled = mem.recall("JWT auth.py - exp/token!", project_id=proj["id"])
        assert len(recalled["memories"]) >= 1
        assert len(recalled["skills"]) >= 1

        # Heartbeat injects relevant memory & skill context automatically
        brief = wf.build_heartbeat_brief(proj["id"], agent_role="codex", task_id=task["id"])
        assert "[Memory]" in brief or "[Skill]" in brief

        # Checkpoint roundtrip
        snap = mem.save_checkpoint()
        assert len(snap["portfolio"]) == 1
        loaded = mem.load_latest_checkpoint()
        assert loaded is not None
        assert loaded["saved_at"] == snap["saved_at"]
    finally:
        db.close()


async def test_mcp_memory_tools_save_and_recall(tmp_path: Path) -> None:
    db = Database(tmp_path / "closecode.db")
    try:
        proj = db.add_project("beta", tmp_path / "beta", is_git=False)
        mcp = create_mcp_server(db, data_dir=tmp_path)
        tools = {t.name for t in await mcp.list_tools()}
        assert {"closecode_search_memory", "closecode_save_memory"}.issubset(tools)

        await mcp.call_tool(
            "closecode_save_memory",
            {
                "title": "Pytest fixture pattern",
                "body": "Use tmp_path for isolated SQLite WAL tests.",
                "scope": "project",
                "project_id": proj["id"],
            },
        )
        res = await mcp.call_tool(
            "closecode_search_memory",
            {"query": "SQLite WAL", "project_id": proj["id"]},
        )
        assert res is not None
    finally:
        db.close()
