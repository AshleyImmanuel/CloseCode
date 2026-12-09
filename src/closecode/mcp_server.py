"""Local stdio MCP server exposing CloseCode Kanban, critique bus, and heartbeat tools."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from closecode.config import default_data_dir
from closecode.db import Database
from closecode.memory import MemoryService
from closecode.workflow import WorkflowEngine


def create_mcp_server(db: Database, data_dir: Path | None = None) -> MCPServer:
    """Create a CloseCode MCPServer backed by the local SQLite database."""
    mem = MemoryService(db=db, data_dir=data_dir or db.db_path.parent)
    engine = WorkflowEngine(db=db, memory_service=mem)
    mcp = MCPServer(
        name="closecode",
        instructions="Coordinate multi-CLI tasks, peer critiques, and @mention messages locally.",
    )

    @mcp.tool(description="Read project Kanban tasks and recent inter-agent messages.")
    def closecode_read_board(project_id: str) -> dict[str, Any]:
        return engine.read_board(project_id)

    @mcp.tool(description="Claim a ready Kanban task for an agent role.")
    def closecode_claim_task(task_id: str, agent_id: str) -> dict[str, Any]:
        return engine.claim_task(task_id=task_id, agent_id=agent_id)

    @mcp.tool(description="Post a note or @mention message to the project collaboration bus.")
    def closecode_post_message(
        project_id: str,
        from_agent: str,
        body: str,
        task_id: str | None = None,
        to_agent: str | None = None,
        kind: str = "note",
    ) -> dict[str, Any]:
        return engine.post_message(
            project_id=project_id,
            from_agent=from_agent,
            body=body,
            task_id=task_id,
            to_agent=to_agent,
            kind=kind,
        )

    @mcp.tool(description="Submit work for peer critique by another agent role.")
    def closecode_request_critique(
        task_id: str,
        from_agent: str,
        reviewer_role: str,
        summary: str,
    ) -> dict[str, Any]:
        return engine.request_critique(
            task_id=task_id,
            from_agent=from_agent,
            reviewer_role=reviewer_role,
            summary=summary,
        )

    @mcp.tool(description="Submit a critique verdict ('approve' or 'request_changes') on a task.")
    def closecode_submit_critique(
        task_id: str,
        reviewer_agent: str,
        verdict: str,
        comments: str,
    ) -> dict[str, Any]:
        return engine.submit_critique(
            task_id=task_id,
            reviewer_agent=reviewer_agent,
            verdict=verdict,
            comments=comments,
        )

    @mcp.tool(description="List recent inter-agent messages for a project or recipient.")
    def closecode_read_messages(
        project_id: str,
        task_id: str | None = None,
        to_agent: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        return db.list_messages(project_id=project_id, task_id=task_id, to_agent=to_agent, limit=limit)

    @mcp.tool(description="Search persistent project/global FTS5 memory and distilled skills.")
    def closecode_search_memory(
        query: str,
        scope: str | None = None,
        project_id: str | None = None,
        limit: int = 5,
    ) -> dict[str, list[dict[str, Any]]]:
        return mem.recall(query=query, project_id=project_id, scope=scope, limit=limit)

    @mcp.tool(description="Save a compressed decision or lesson into persistent SQLite+FTS5 memory.")
    def closecode_save_memory(
        title: str,
        body: str,
        scope: str = "project",
        kind: str = "note",
        project_id: str | None = None,
        task_id: str | None = None,
    ) -> dict[str, Any]:
        return mem.save_memory(
            title=title,
            body=body,
            scope=scope,
            kind=kind,
            project_id=project_id,
            source_task_id=task_id,
        )

    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(description="CloseCode local stdio MCP server")
    parser.add_argument("--db", type=Path, default=default_data_dir() / "closecode.db")
    args = parser.parse_args()

    db = Database(args.db)
    try:
        server = create_mcp_server(db)
        server.run(transport="stdio")
    finally:
        db.close()


if __name__ == "__main__":
    main()
