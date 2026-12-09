"""REST contract tests for Milestone 2 workflow, critique loop, and heartbeat endpoints."""

from pathlib import Path

from fastapi.testclient import TestClient

from closecode.config import RuntimeConfig
from closecode.server import create_app


def test_workflow_rest_critique_approval_and_heartbeat(tmp_path: Path) -> None:
    cfg = RuntimeConfig.load(data_dir=tmp_path / "data", port=7556)
    app = create_app(config=cfg, allow_test_host=True)
    headers = {"Authorization": f"Bearer {cfg.bearer_token}"}
    proj_dir = tmp_path / "repo"
    proj_dir.mkdir()

    with TestClient(app) as client:
        proj = client.post(
            "/api/projects",
            headers=headers,
            json={"name": "repo", "root_path": str(proj_dir), "goals": ["Ship M2"]},
        ).json()

        t1 = client.post(
            "/api/tasks",
            headers=headers,
            json={"project_id": proj["id"], "title": "Build API", "topology": "critique"},
        ).json()
        t2 = client.post(
            "/api/tasks",
            headers=headers,
            json={
                "project_id": proj["id"],
                "title": "Build UI",
                "topology": "solo",
                "depends_on": [t1["id"]],
            },
        ).json()
        assert t2["status"] == "backlog"

        claimed = client.post(f"/api/tasks/{t1['id']}/claim", headers=headers, json={"agent_id": "codex"}).json()
        assert claimed["status"] == "in_progress"

        req = client.post(
            f"/api/tasks/{t1['id']}/request-critique",
            headers=headers,
            json={"from_agent": "codex", "reviewer_role": "claude", "summary": "API ready"},
        ).json()
        assert req["status"] == "critique"

        hb = client.post(
            "/api/heartbeats/trigger",
            headers=headers,
            json={"project_id": proj["id"], "agent_role": "claude", "task_id": t1["id"]},
        ).json()
        assert "Build API" in hb["brief"]
        assert "please critique: API ready" in hb["brief"]

        approved = client.post(
            f"/api/tasks/{t1['id']}/critique",
            headers=headers,
            json={"reviewer_agent": "claude", "verdict": "approve", "comments": "LGTM", "require_human_merge": True},
        ).json()
        assert approved["status"] == "waiting_approval"

        pending = client.get("/api/approvals?status_filter=pending", headers=headers).json()
        assert len(pending) == 1
        client.post(f"/api/approvals/{pending[0]['id']}/decide", headers=headers, json={"decision": "approved"})

        tasks = {t["id"]: t for t in client.get(f"/api/tasks?project_id={proj['id']}", headers=headers).json()}
        assert tasks[t1["id"]]["status"] == "done"
        assert tasks[t2["id"]]["status"] == "ready"
