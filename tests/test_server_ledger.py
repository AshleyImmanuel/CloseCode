"""REST integration tests for Milestone 3 Token Ledger, budget hard-stops, cooldowns, and optimizer."""

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from closecode.adapters import AdapterRegistry, AdapterSpec
from closecode.config import RuntimeConfig
from closecode.server import create_app


def test_ledger_budget_override_quota_fallback_and_compressor(tmp_path: Path) -> None:
    cfg = RuntimeConfig.load(data_dir=tmp_path / "data", port=7557)
    reg = AdapterRegistry()
    reg.register(AdapterSpec(name="claude", display_name="Claude", binary=sys.executable))
    reg.register(AdapterSpec(name="codex", display_name="Codex", binary=sys.executable))
    app = create_app(config=cfg, registry=reg, allow_test_host=True)
    headers = {"Authorization": f"Bearer {cfg.bearer_token}"}
    proj_dir = tmp_path / "repo"
    proj_dir.mkdir()

    with TestClient(app) as client:
        proj = client.post(
            "/api/projects",
            headers=headers,
            json={"name": "repo", "root_path": str(proj_dir), "goals": ["Optimize tokens"]},
        ).json()
        task = client.post(
            "/api/tasks",
            headers=headers,
            json={"project_id": proj["id"], "title": "Token budget test", "budget_turns": 2},
        ).json()

        # 2 turns hits 100% -> waiting_approval + budget_exceeded approval
        rec = client.post(
            "/api/ledger/record",
            headers=headers,
            json={
                "project_id": proj["id"],
                "agent_id": "claude",
                "task_id": task["id"],
                "turns": 2,
                "est_input_tokens": 250,
                "saved_tokens": 90,
            },
        ).json()
        assert rec["budget"]["state"] == "exceeded"

        pending = client.get("/api/approvals?status_filter=pending", headers=headers).json()
        assert any(a["action_type"] == "budget_exceeded" for a in pending)
        appr_id = next(a["id"] for a in pending if a["action_type"] == "budget_exceeded")

        # Approving grants +10 turns headroom and resets task to ready
        client.post(f"/api/approvals/{appr_id}/decide", headers=headers, json={"decision": "approved"})
        refreshed = [t for t in client.get(f"/api/tasks?project_id={proj['id']}", headers=headers).json() if t["id"] == task["id"]][0]
        assert refreshed["status"] == "ready"
        assert refreshed["budget_turns"] == 12

        # Cooldown on claude routes to codex
        client.post("/api/quota/cooldown", headers=headers, json={"adapter_type": "claude", "seconds": 120})
        route = client.get("/api/quota/route?preferred=claude", headers=headers).json()
        assert route["selected"] == "codex"

        # Auto-fallback spawns codex instead of claude
        sess = client.post(
            "/api/sessions",
            headers=headers,
            json={
                "project_id": proj["id"],
                "adapter": "claude",
                "isolation_mode": "shared",
                "auto_fallback": True,
                "extra_args": ["-c", "print('ok')"],
            },
        ).json()
        assert sess["adapter_type"] == "codex"
        client.post(f"/api/sessions/{sess['id']}/stop", headers=headers, json={})

        # Clear cooldown and inspect ledger summary
        client.post("/api/quota/clear", headers=headers, json={"adapter_type": "claude"})
        summary = client.get(f"/api/ledger/summary?project_id={proj['id']}", headers=headers).json()
        assert summary["totals"]["turns"] == 2
        assert summary["totals"]["saved_tokens"] == 90
        assert "retoken" in summary

        # Optimizer endpoint
        comp = client.post(
            "/api/optimizer/compress",
            headers=headers,
            json={"text": "Please make sure to check the file `app.py` before editing.", "kind": "prompt"},
        ).json()
        assert comp["saved_tokens"] >= 1
