"""CloseCode CLI entrypoint for managing the local server, TUI, Web UI, and projects."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any

import httpx
import typer
import uvicorn

from closecode.config import DEFAULT_PORT, LOOPBACK_HOST, RuntimeConfig
from closecode.server import create_app
from closecode.tui import CloseCodeTui

app = typer.Typer(name="closecode", help="Local-first open-source Agentic Workflow ERP")
project_app = typer.Typer(help="Manage registered local projects")
app.add_typer(project_app, name="project")


def _health_ok(host: str, port: int, token: str) -> bool:
    try:
        with httpx.Client(trust_env=False, timeout=1.5) as client:
            resp = client.get(
                f"http://{host}:{port}/api/health",
                headers={"Authorization": f"Bearer {token}"},
            )
            return resp.status_code == 200
    except Exception:
        return False


def ensure_server_running(port: int = DEFAULT_PORT) -> tuple[str, str]:
    """Return (base_url, token) for an active local server, starting one if needed."""
    existing = RuntimeConfig.read_runtime_info()
    if existing:
        host = str(existing.get("host", LOOPBACK_HOST))
        e_port = int(existing.get("port", port))
        token = str(existing.get("token", ""))
        if token and _health_ok(host, e_port, token):
            return f"http://{host}:{e_port}", token

    cfg = RuntimeConfig.load(port=port)
    env = dict(os.environ)
    env["CLOSECODE_SERVER_TOKEN"] = cfg.bearer_token
    creationflags = 0
    if sys.platform == "win32":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS

    subprocess.Popen(
        [sys.executable, "-m", "closecode.cli", "_serve", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=creationflags,
    )

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        info = RuntimeConfig.read_runtime_info()
        if info and _health_ok(LOOPBACK_HOST, int(info["port"]), str(info["token"])):
            return f"http://{LOOPBACK_HOST}:{info['port']}", str(info["token"])
        time.sleep(0.2)
    raise RuntimeError("CloseCode local server failed to start within 10 seconds")


@app.command("_serve", hidden=True)
def _serve(port: int = typer.Option(DEFAULT_PORT)) -> None:
    """Internal foreground server runner."""
    cfg = RuntimeConfig.load(port=port)
    env_token = os.environ.get("CLOSECODE_SERVER_TOKEN")
    if env_token:
        cfg.bearer_token = env_token

    fastapi_app = create_app(config=cfg)
    uvi_config = uvicorn.Config(
        fastapi_app,
        host=cfg.host,
        port=cfg.port,
        log_level="warning",
    )
    server = uvicorn.Server(uvi_config)
    cfg.write_runtime_info(pid=os.getpid(), actual_port=cfg.port)
    try:
        asyncio.run(server.serve())
    finally:
        cfg.clear_runtime_info()


@app.command()
def start(
    port: int = typer.Option(DEFAULT_PORT, help="Loopback TCP port on 127.0.0.1"),
    foreground: bool = typer.Option(False, help="Run server in the current terminal"),
) -> None:
    """Start the local CloseCode loopback server."""
    if foreground:
        _serve(port=port)
        return
    base_url, _token = ensure_server_running(port=port)
    typer.echo(f"CloseCode server running at {base_url}")


@app.command()
def stop() -> None:
    """Stop the running CloseCode local server."""
    info = RuntimeConfig.read_runtime_info()
    if not info:
        typer.echo("CloseCode server is not running.")
        return
    pid = int(info.get("pid", 0))
    if pid > 0:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
        else:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
    RuntimeConfig.load().clear_runtime_info()
    typer.echo("CloseCode server stopped.")


@app.command()
def status() -> None:
    """Show CloseCode server, projects, and active sessions summary."""
    info = RuntimeConfig.read_runtime_info()
    if not info:
        typer.echo("Status: stopped")
        return
    host = str(info["host"])
    port = int(info["port"])
    token = str(info["token"])
    if not _health_ok(host, port, token):
        typer.echo("Status: stale runtime.json (server unreachable)")
        return
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(trust_env=False, timeout=3.0) as client:
        projects = client.get(f"http://{host}:{port}/api/projects", headers=headers).json()
        sessions = client.get(f"http://{host}:{port}/api/sessions", headers=headers).json()
    typer.echo(f"Status: running at http://{host}:{port} (pid {info.get('pid')})")
    typer.echo(f"Projects: {len(projects)} | Sessions: {len(sessions)}")


@app.command()
def tui(port: int = typer.Option(DEFAULT_PORT, help="Server port")) -> None:
    """Launch the Textual TUI cockpit (auto-starts local server if needed)."""
    base_url, token = ensure_server_running(port=port)
    CloseCodeTui(base_url=base_url, token=token).run()


@app.command()
def web(
    port: int = typer.Option(DEFAULT_PORT, help="Server port"),
    no_open: bool = typer.Option(False, help="Print URL without opening browser"),
) -> None:
    """Open the local Web ERP dashboard (auto-starts server if needed)."""
    base_url, token = ensure_server_running(port=port)
    url = f"{base_url}/#token={token}"
    typer.echo(f"CloseCode Web ERP: {url}")
    if not no_open:
        webbrowser.open(url)


@project_app.command("add")
def project_add(
    path: Path = typer.Argument(..., help="Local directory path of the project"),
    name: str | None = typer.Option(None, help="Display name (defaults to directory name)"),
    port: int = typer.Option(DEFAULT_PORT, help="Server port"),
) -> None:
    """Register a local project folder with CloseCode."""
    resolved = path.expanduser().resolve()
    base_url, token = ensure_server_running(port=port)
    with httpx.Client(trust_env=False, timeout=5.0) as client:
        resp = client.post(
            f"{base_url}/api/projects",
            headers={"Authorization": f"Bearer {token}"},
            json={"name": name or resolved.name, "root_path": str(resolved), "goals": []},
        )
    resp.raise_for_status()
    proj: dict[str, Any] = resp.json()
    typer.echo(f"Registered project {proj['name']} ({proj['id']}) git={proj['is_git']}")


def main() -> None:
    """Console script entry point."""
    app()


if __name__ == "__main__":
    main()
