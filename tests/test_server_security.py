"""Security and REST/WebSocket contract tests for the loopback FastAPI server."""

import sys
from pathlib import Path

from fastapi.testclient import TestClient

from closecode.adapters import AdapterRegistry, AdapterSpec
from closecode.config import RuntimeConfig
from closecode.server import create_app


def _make_client(tmp_path: Path) -> tuple[TestClient, RuntimeConfig, dict[str, str]]:
    cfg = RuntimeConfig.load(data_dir=tmp_path / "data", port=7555)
    reg = AdapterRegistry()
    reg.register(AdapterSpec(name="mock_cli", display_name="Mock CLI", binary=sys.executable))
    app = create_app(config=cfg, registry=reg, allow_test_host=True)
    headers = {"Authorization": f"Bearer {cfg.bearer_token}"}
    return TestClient(app), cfg, headers


def test_server_blocks_missing_token_bad_host_and_foreign_origin(tmp_path: Path) -> None:
    client, _cfg, headers = _make_client(tmp_path)
    with client:
        # Missing bearer token -> 401
        assert client.get("/api/health").status_code == 401
        # Invalid bearer token -> 401
        assert client.get("/api/health", headers={"Authorization": "Bearer wrong"}).status_code == 401
        # Valid bearer token -> 200
        assert client.get("/api/health", headers=headers).status_code == 200
        # DNS rebinding / foreign Host header -> 403
        assert client.get("/api/health", headers={**headers, "Host": "evil.attacker.com"}).status_code == 403
        # Cross-origin browser request -> 403
        assert client.get("/api/health", headers={**headers, "Origin": "https://evil.attacker.com"}).status_code == 403


def test_project_session_policy_and_ws_pty_roundtrip(tmp_path: Path) -> None:
    client, cfg, headers = _make_client(tmp_path)
    proj_dir = tmp_path / "myproj"
    proj_dir.mkdir()

    with client:
        proj_resp = client.post(
            "/api/projects",
            headers=headers,
            json={"name": "myproj", "root_path": str(proj_dir), "goals": ["test"]},
        )
        assert proj_resp.status_code == 201
        proj = proj_resp.json()

        # Policy check creates approval for git push
        check_resp = client.post(
            "/api/policy/check-command",
            headers=headers,
            json={"project_id": proj["id"], "command": "git push origin main"},
        )
        assert check_resp.status_code == 200
        check_data = check_resp.json()
        assert check_data["decision"] == "ask_human"
        appr_id = check_data["approval"]["id"]

        decide_resp = client.post(
            f"/api/approvals/{appr_id}/decide",
            headers=headers,
            json={"decision": "approved"},
        )
        assert decide_resp.status_code == 200
        assert decide_resp.json()["status"] == "approved"

        # Spawn interactive Python ConPTY session
        sess_resp = client.post(
            "/api/sessions",
            headers=headers,
            json={
                "project_id": proj["id"],
                "adapter": "mock_cli",
                "isolation_mode": "shared",
                "extra_args": ["-u", "-c", "import sys; print('WS_READY', flush=True); print('GOT:' + sys.stdin.readline().strip(), flush=True)"],
            },
        )
        assert sess_resp.status_code == 201
        sess_id = sess_resp.json()["id"]

        with client.websocket_connect(f"/ws/pty/{sess_id}?token={cfg.bearer_token}") as ws:
            seen = ""
            for _ in range(30):
                msg = ws.receive_json()
                if msg.get("type") == "pty_output":
                    seen += msg["data"]
                if "WS_READY" in seen:
                    break
            assert "WS_READY" in seen

            ws.send_json({"type": "input", "data": "ping_ws\r\n"})
            for _ in range(30):
                msg = ws.receive_json()
                if msg.get("type") == "pty_output":
                    seen += msg["data"]
                if "GOT:ping_ws" in seen:
                    break
            assert "GOT:ping_ws" in seen

        stop_resp = client.post(f"/api/sessions/{sess_id}/stop", headers=headers, json={"cleanup_worktree": False})
        assert stop_resp.status_code == 200
        assert stop_resp.json()["status"] == "stopped"
