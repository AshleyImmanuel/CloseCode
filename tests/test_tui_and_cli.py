"""Tests for Textual TUI cockpit and CLI commands against a live loopback server."""

import asyncio
import socket
import threading
import time
from pathlib import Path

import httpx
import uvicorn
from typer.testing import CliRunner

from closecode.cli import app as cli_app
from closecode.config import RuntimeConfig
from closecode.server import create_app
from closecode.tui import CloseCodeTui


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def test_textual_tui_loads_projects_and_adapters_from_loopback_server(tmp_path: Path) -> None:
    port = _free_port()
    cfg = RuntimeConfig.load(data_dir=tmp_path / "data", port=port)
    fastapi_app = create_app(config=cfg)
    server = uvicorn.Server(uvicorn.Config(fastapi_app, host="127.0.0.1", port=port, log_level="error"))

    thread = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    headers = {"Authorization": f"Bearer {cfg.bearer_token}"}
    try:
        with httpx.Client(trust_env=False, timeout=2.0) as http:
            for _ in range(40):
                try:
                    if http.get(f"{base_url}/api/health", headers=headers).status_code == 200:
                        break
                except Exception:
                    time.sleep(0.1)

            proj_dir = tmp_path / "demo_proj"
            proj_dir.mkdir()
            resp = http.post(
                f"{base_url}/api/projects",
                headers=headers,
                json={"name": "demo_proj", "root_path": str(proj_dir), "goals": []},
            )
            assert resp.status_code == 201, resp.text

        tui_app = CloseCodeTui(base_url=base_url, token=cfg.bearer_token)
        async with tui_app.run_test() as pilot:
            await pilot.pause(0.3)
            assert len(tui_app.projects) == 1
            assert tui_app.projects[0]["name"] == "demo_proj"
            names = {a["name"] for a in tui_app.adapters}
            assert {"claude", "codex", "agy"}.issubset(names)
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)


def test_cli_status_when_stopped(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLOSECODE_DATA_DIR", str(tmp_path / "empty_data"))
    runner = CliRunner()
    result = runner.invoke(cli_app, ["status"])
    assert result.exit_code == 0
    assert "stopped" in result.output.lower()
