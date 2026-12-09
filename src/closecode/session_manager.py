"""ConPTY session manager for running multiple CLI agents concurrently on Windows."""

from __future__ import annotations

import asyncio
import contextlib
import subprocess
import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from winpty import PtyProcess

from closecode.adapters.base import AgentState, BaseCliAdapter
from closecode.adapters.registry import AdapterRegistry
from closecode.config import redact_secrets
from closecode.db import Database
from closecode.policy import GovernancePolicy
from closecode.worktree import SharedLockRegistry, WorktreeHandle, create_worktree, remove_worktree

EventCallback = Callable[[dict[str, Any]], Awaitable[None] | None]


@dataclass(slots=True)
class LiveSession:
    """In-memory handle for an active ConPTY CLI session."""

    session_id: str
    project_id: str
    adapter: BaseCliAdapter
    pty: PtyProcess
    workdir: Path
    isolation_mode: str
    worktree_handle: WorktreeHandle | None = None
    state: AgentState = AgentState.WORKING
    output_buffer: deque[str] = field(default_factory=lambda: deque(maxlen=400))
    subscribers: set[asyncio.Queue[dict[str, Any]]] = field(default_factory=set)
    reader_thread: threading.Thread | None = None
    stop_requested: bool = False


class SessionManager:
    """Spawns, multiplexes, and cleanly tears down concurrent Windows ConPTY sessions."""

    def __init__(
        self,
        db: Database,
        registry: AdapterRegistry | None = None,
        lock_registry: SharedLockRegistry | None = None,
        on_rate_limit: Callable[[str], None] | None = None,
    ) -> None:
        self.db = db
        self.registry = registry or AdapterRegistry()
        self.lock_registry = lock_registry or SharedLockRegistry()
        self.on_rate_limit = on_rate_limit
        self._sessions: dict[str, LiveSession] = {}
        self._event_listeners: set[asyncio.Queue[dict[str, Any]]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Bind the asyncio event loop used to dispatch PTY output events."""
        self._loop = loop

    def subscribe_events(self) -> asyncio.Queue[dict[str, Any]]:
        """Subscribe to global session/approval lifecycle events."""
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)
        self._event_listeners.add(q)
        return q

    def unsubscribe_events(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._event_listeners.discard(q)

    def subscribe_pty(self, session_id: str) -> tuple[list[str], asyncio.Queue[dict[str, Any]]]:
        """Return buffered terminal history plus a live queue for session_id."""
        live = self._sessions.get(session_id)
        if live is None:
            raise KeyError(f"Session not active: {session_id}")
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1000)
        live.subscribers.add(q)
        return list(live.output_buffer), q

    def unsubscribe_pty(self, session_id: str, q: asyncio.Queue[dict[str, Any]]) -> None:
        live = self._sessions.get(session_id)
        if live is not None:
            live.subscribers.discard(q)

    def spawn_session(
        self,
        project_id: str,
        adapter_name: str,
        isolation_mode: str = "worktree",
        extra_args: list[str] | None = None,
        argv_override: list[str] | None = None,
        rows: int = 30,
        cols: int = 120,
    ) -> dict[str, Any]:
        """Spawn a CLI agent session inside Windows ConPTY."""
        project = self.db.get_project(project_id)
        if project is None:
            raise KeyError(f"Unknown project: {project_id}")

        adapter = self.registry.get(adapter_name)
        if argv_override is None:
            detected = adapter.detect()
            if not detected.available:
                raise FileNotFoundError(f"CLI binary '{adapter.spec.binary}' not found on PATH")
            argv = adapter.build_argv(extra_args=extra_args)
        else:
            argv = list(argv_override)

        session_id = f"sess_{uuid.uuid4().hex[:10]}"
        project_root = Path(project["root_path"])
        policy = GovernancePolicy.load(
            project_root,
            Path(project["policy_path"]) if project["policy_path"] else None,
        )

        wt_handle: WorktreeHandle | None = None
        workdir = project_root
        actual_isolation = isolation_mode
        if isolation_mode == "worktree" and project["is_git"]:
            wt_handle = create_worktree(project_root, session_id)
            workdir = wt_handle.worktree_path
        elif isolation_mode == "worktree" and not project["is_git"]:
            actual_isolation = "shared"

        env = policy.scrub_env(
            extra_env={
                "CLOSECODE_SESSION_ID": session_id,
                "CLOSECODE_PROJECT_ID": project_id,
                **adapter.spec.env_overrides,
            }
        )

        try:
            pty = PtyProcess.spawn(argv, cwd=str(workdir), env=env, dimensions=(rows, cols))
        except Exception:
            if wt_handle is not None:
                remove_worktree(wt_handle.repo_root, wt_handle.worktree_path, wt_handle.branch_name, force=True)
            raise

        pid = getattr(pty, "pid", None)
        record = self.db.create_session(
            session_id=session_id,
            project_id=project_id,
            agent_id=adapter_name,
            adapter_type=adapter_name,
            isolation_mode=actual_isolation,
            workdir=str(workdir),
            worktree_path=str(wt_handle.worktree_path) if wt_handle else None,
            branch_name=wt_handle.branch_name if wt_handle else None,
            status=AgentState.WORKING.value,
            pid=pid,
        )
        self.db.append_audit(
            actor="session_manager",
            event_type="session_spawned",
            detail={"adapter": adapter_name, "isolation": actual_isolation, "workdir": str(workdir)},
            project_id=project_id,
            session_id=session_id,
        )

        live = LiveSession(
            session_id=session_id,
            project_id=project_id,
            adapter=adapter,
            pty=pty,
            workdir=workdir,
            isolation_mode=actual_isolation,
            worktree_handle=wt_handle,
        )
        self._sessions[session_id] = live
        self._start_reader(live)
        self._emit_global({"type": "session_created", "session": record})
        return record

    def _start_reader(self, live: LiveSession) -> None:
        def _pump() -> None:
            while not live.stop_requested:
                try:
                    chunk = live.pty.read(4096)
                except EOFError:
                    break
                except OSError:
                    break
                if not chunk:
                    if not live.pty.isalive():
                        break
                    continue
                live.output_buffer.append(chunk)
                self._push_pty_event(live, {"type": "pty_output", "session_id": live.session_id, "data": chunk})
                new_state = live.adapter.classify_output(chunk)
                if new_state is not None and new_state != live.state:
                    live.state = new_state
                    self.db.update_session_status(live.session_id, new_state.value)
                    self._emit_global(
                        {
                            "type": "session_state",
                            "session_id": live.session_id,
                            "status": new_state.value,
                        }
                    )
                    if new_state == AgentState.WAITING_APPROVAL:
                        appr = self.db.create_approval(
                            project_id=live.project_id,
                            session_id=live.session_id,
                            action_type="cli_prompt",
                            payload={"excerpt": redact_secrets(chunk[-300:])},
                        )
                        self._emit_global({"type": "approval_created", "approval": appr})
                    elif new_state == AgentState.RATE_LIMITED and self.on_rate_limit is not None:
                        self.on_rate_limit(live.adapter.spec.name)

            final_state = AgentState.STOPPED
            if not live.stop_requested:
                exit_code = getattr(live.pty, "exitstatus", None)
                final_state = AgentState.IDLE if exit_code in (0, None) else AgentState.ERRORED
            live.state = final_state
            self.db.update_session_status(live.session_id, final_state.value)
            self._push_pty_event(live, {"type": "pty_exit", "session_id": live.session_id, "status": final_state.value})
            self._emit_global({"type": "session_state", "session_id": live.session_id, "status": final_state.value})

        t = threading.Thread(target=_pump, name=f"pty-reader-{live.session_id}", daemon=True)
        live.reader_thread = t
        t.start()

    def _push_pty_event(self, live: LiveSession, event: dict[str, Any]) -> None:
        if self._loop is None or self._loop.is_closed():
            for q in list(live.subscribers):
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(event)
            return

        def _deliver() -> None:
            for q in list(live.subscribers):
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(event)

        self._loop.call_soon_threadsafe(_deliver)

    def emit_event(self, event: dict[str, Any]) -> None:
        """Broadcast a lifecycle event to all connected /ws/events clients."""
        self._emit_global(event)

    def _emit_global(self, event: dict[str, Any]) -> None:
        if self._loop is None or self._loop.is_closed():
            for q in list(self._event_listeners):
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(event)
            return

        def _deliver() -> None:
            for q in list(self._event_listeners):
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(event)

        self._loop.call_soon_threadsafe(_deliver)

    def send_input(self, session_id: str, data: str) -> None:
        """Write raw keystrokes or prompt text into a live ConPTY session."""
        live = self._sessions.get(session_id)
        if live is None:
            raise KeyError(f"Session not active: {session_id}")
        if live.state in (AgentState.IDLE, AgentState.WAITING_APPROVAL):
            live.state = AgentState.WORKING
            self.db.update_session_status(session_id, AgentState.WORKING.value)
        live.pty.write(data)

    def resize(self, session_id: str, rows: int, cols: int) -> None:
        """Resize the Windows ConPTY viewport."""
        live = self._sessions.get(session_id)
        if live is None:
            raise KeyError(f"Session not active: {session_id}")
        live.pty.setwinsize(rows, cols)

    def get_buffer(self, session_id: str) -> str:
        """Return captured buffered terminal output for session_id."""
        live = self._sessions.get(session_id)
        if live is None:
            return ""
        return "".join(live.output_buffer)

    def stop_session(self, session_id: str, cleanup_worktree: bool = False) -> dict[str, Any] | None:
        """Terminate a live session process tree and optionally remove its worktree."""
        live = self._sessions.get(session_id)
        if live is not None:
            live.stop_requested = True
            pid = getattr(live.pty, "pid", None)
            with contextlib.suppress(Exception):
                live.pty.terminate(force=True)
            with contextlib.suppress(Exception):
                live.pty.close()
            if pid and live.pty.isalive():
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    check=False,
                )
            if live.reader_thread and live.reader_thread.is_alive():
                live.reader_thread.join(timeout=2.0)
            self.lock_registry.release_session(session_id)
            if cleanup_worktree and live.worktree_handle is not None:
                remove_worktree(
                    live.worktree_handle.repo_root,
                    live.worktree_handle.worktree_path,
                    live.worktree_handle.branch_name,
                    force=True,
                )
            self._sessions.pop(session_id, None)

        updated = self.db.update_session_status(session_id, AgentState.STOPPED.value)
        self.db.append_audit(
            actor="session_manager",
            event_type="session_stopped",
            detail={"cleanup_worktree": cleanup_worktree},
            project_id=updated["project_id"] if updated else None,
            session_id=session_id,
        )
        return updated

    def stop_all(self) -> None:
        """Stop all active sessions cleanly during server shutdown."""
        for sid in list(self._sessions.keys()):
            self.stop_session(sid, cleanup_worktree=False)
