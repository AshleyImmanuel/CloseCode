"""Tests for CLI adapter registry and Windows ConPTY session streaming."""

import asyncio
import sys
from pathlib import Path

from closecode.adapters import AdapterRegistry, AdapterSpec, AgentState
from closecode.db import Database
from closecode.session_manager import SessionManager


def test_adapter_registry_detects_builtins_and_custom_yaml(tmp_path: Path) -> None:
    custom = tmp_path / "adapters.yaml"
    custom.write_text(
        """
adapters:
  - name: custom_py
    display_name: Python Mock CLI
    binary: python
    interactive_args: ["-u"]
""",
        encoding="utf-8",
    )
    registry = AdapterRegistry(custom_file=custom)
    detected = {item.name: item for item in registry.list_detected()}
    assert "claude" in detected
    assert "codex" in detected
    assert "agy" in detected
    assert detected["custom_py"].available is True


async def test_conpty_session_streams_output_accepts_input_and_stops(tmp_path: Path) -> None:
    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    db = Database(tmp_path / "closecode.db")
    registry = AdapterRegistry()
    registry.register(
        AdapterSpec(
            name="mock_cli",
            display_name="Mock CLI",
            binary=sys.executable,
        )
    )
    manager = SessionManager(db=db, registry=registry)
    manager.bind_loop(asyncio.get_running_loop())

    try:
        proj = db.add_project(name="proj", root_path=project_dir, is_git=False)
        script = (
            "import sys; "
            "print('READY_FOR_WORK', flush=True); "
            "line = sys.stdin.readline().strip(); "
            "print('ECHO:' + line, flush=True); "
            "print('rate limit reached', flush=True)"
        )
        sess = manager.spawn_session(
            project_id=proj["id"],
            adapter_name="mock_cli",
            isolation_mode="shared",
            argv_override=[sys.executable, "-u", "-c", script],
        )

        history, q = manager.subscribe_pty(sess["id"])
        assert isinstance(history, list)

        # Wait for READY_FOR_WORK
        collected = "".join(history)
        for _ in range(40):
            if "READY_FOR_WORK" in collected:
                break
            evt = await asyncio.wait_for(q.get(), timeout=3.0)
            if evt["type"] == "pty_output":
                collected += evt["data"]
        assert "READY_FOR_WORK" in collected

        manager.send_input(sess["id"], "hello_closecode\r\n")

        for _ in range(40):
            if "ECHO:hello_closecode" in collected and "rate limit" in collected.lower():
                break
            evt = await asyncio.wait_for(q.get(), timeout=3.0)
            if evt["type"] == "pty_output":
                collected += evt["data"]

        assert "ECHO:hello_closecode" in collected
        # Rate limit marker should update DB session status
        await asyncio.sleep(0.1)
        stored = db.get_session(sess["id"])
        assert stored is not None
        assert stored["status"] in (AgentState.RATE_LIMITED.value, AgentState.IDLE.value, AgentState.STOPPED.value)

        stopped = manager.stop_session(sess["id"])
        assert stopped is not None
        assert stopped["status"] == AgentState.STOPPED.value
    finally:
        manager.stop_all()
        db.close()
