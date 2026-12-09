"""End-to-end Milestone 1-4 smoke test: simultaneous multi-project + parallel worktree agents + critique + ledger + skill distillation."""

import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from closecode.adapters import AdapterRegistry, AdapterSpec
from closecode.config import RuntimeConfig
from closecode.server import create_app


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "e2e@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "E2E"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "main.py").write_text("def hello(): return 'v1'\n", encoding="utf-8")
    subprocess.run(["git", "add", "main.py"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)


def test_e2e_simultaneous_multi_project_erp_workflow(tmp_path: Path) -> None:
    cfg = RuntimeConfig.load(data_dir=tmp_path / "data", port=7558)
    reg = AdapterRegistry()
    for name in ("claude", "codex", "agy"):
        reg.register(AdapterSpec(name=name, display_name=name.title(), binary=sys.executable))

    app = create_app(config=cfg, registry=reg, allow_test_host=True)
    headers = {"Authorization": f"Bearer {cfg.bearer_token}"}

    alpha = tmp_path / "proj_alpha"
    beta = tmp_path / "proj_beta"
    _init_git_repo(alpha)
    beta.mkdir()

    with TestClient(app) as client:
        p_alpha = client.post("/api/projects", headers=headers, json={"name": "alpha", "root_path": str(alpha), "goals": ["Ship API"]}).json()
        p_beta = client.post("/api/projects", headers=headers, json={"name": "beta", "root_path": str(beta), "goals": ["Ship Docs"]}).json()

        # Spawn 3 agents simultaneously: 2 parallel worktrees on alpha, 1 shared on beta
        s1 = client.post(
            "/api/sessions",
            headers=headers,
            json={"project_id": p_alpha["id"], "adapter": "claude", "isolation_mode": "worktree", "extra_args": ["-u", "-c", "import time; time.sleep(0.3)"]},
        ).json()
        s2 = client.post(
            "/api/sessions",
            headers=headers,
            json={"project_id": p_alpha["id"], "adapter": "codex", "isolation_mode": "worktree", "extra_args": ["-u", "-c", "import time; time.sleep(0.3)"]},
        ).json()
        s3 = client.post(
            "/api/sessions",
            headers=headers,
            json={"project_id": p_beta["id"], "adapter": "agy", "isolation_mode": "shared", "extra_args": ["-u", "-c", "import time; time.sleep(0.3)"]},
        ).json()
        assert s1["branch_name"] != s2["branch_name"]
        assert s3["isolation_mode"] == "shared"

        # Task workflow + peer critique + approval gate on alpha
        t_alpha = client.post("/api/tasks", headers=headers, json={"project_id": p_alpha["id"], "title": "Implement endpoint", "topology": "critique"}).json()
        client.post(f"/api/tasks/{t_alpha['id']}/claim", headers=headers, json={"agent_id": "codex"})
        client.post(f"/api/tasks/{t_alpha['id']}/request-critique", headers=headers, json={"from_agent": "codex", "reviewer_role": "claude", "summary": "Ready"})
        client.post(f"/api/tasks/{t_alpha['id']}/critique", headers=headers, json={"reviewer_agent": "claude", "verdict": "request_changes", "comments": "Fix edge case"})
        client.post(f"/api/tasks/{t_alpha['id']}/claim", headers=headers, json={"agent_id": "codex"})
        client.post(f"/api/tasks/{t_alpha['id']}/request-critique", headers=headers, json={"from_agent": "codex", "reviewer_role": "claude", "summary": "Fixed edge case"})
        client.post(f"/api/tasks/{t_alpha['id']}/critique", headers=headers, json={"reviewer_agent": "claude", "verdict": "approve", "comments": "Verified"})

        # Policy gate check on beta
        pol = client.post("/api/policy/check-command", headers=headers, json={"project_id": p_beta["id"], "command": "git push origin main"}).json()
        assert pol["decision"] == "ask_human"
        client.post(f"/api/approvals/{pol['approval']['id']}/decide", headers=headers, json={"decision": "approved"})

        # Record usage + distill skill + save checkpoint
        client.post("/api/ledger/record", headers=headers, json={"project_id": p_alpha["id"], "agent_id": "codex", "task_id": t_alpha["id"], "turns": 2, "est_input_tokens": 300, "saved_tokens": 110})
        dist = client.post(f"/api/tasks/{t_alpha['id']}/distill", headers=headers, json={"summary": "Endpoint edge-case fixed"}).json()
        assert dist["skill"] is not None

        snap = client.post("/api/checkpoints/save", headers=headers, json={}).json()
        assert len(snap["portfolio"]) == 2

        portfolio = client.get("/api/portfolio", headers=headers).json()
        assert len(portfolio) == 2
        alpha_roll = next(item for item in portfolio if item["project"]["id"] == p_alpha["id"])
        assert alpha_roll["task_counts"].get("done") == 1
        assert alpha_roll["usage"]["saved_tokens"] == 110
        assert alpha_roll["memory_count"] >= 1

        for sid in (s1["id"], s2["id"], s3["id"]):
            client.post(f"/api/sessions/{sid}/stop", headers=headers, json={"cleanup_worktree": True})
