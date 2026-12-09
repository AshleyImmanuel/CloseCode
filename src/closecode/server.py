"""Loopback-only FastAPI REST and WebSocket control-plane server."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from closecode import __version__
from closecode.adapters import AdapterRegistry
from closecode.config import RuntimeConfig
from closecode.db import Database
from closecode.policy import GovernancePolicy
from closecode.session_manager import SessionManager
from closecode.workflow import WorkflowEngine
from closecode.worktree import get_workspace_diff, is_git_repo

LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})


class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    root_path: str = Field(min_length=1)
    goals: list[str] = Field(default_factory=list)


class SessionSpawnRequest(BaseModel):
    project_id: str
    adapter: str
    isolation_mode: str = Field(default="worktree", pattern="^(worktree|shared)$")
    extra_args: list[str] = Field(default_factory=list)
    rows: int = Field(default=30, ge=5, le=200)
    cols: int = Field(default=120, ge=20, le=500)


class SessionInputRequest(BaseModel):
    data: str


class SessionStopRequest(BaseModel):
    cleanup_worktree: bool = False


class ApprovalDecisionRequest(BaseModel):
    decision: str = Field(pattern="^(approved|denied)$")
    send_pty_confirm: bool = False


class CommandCheckRequest(BaseModel):
    project_id: str
    session_id: str | None = None
    command: str = Field(min_length=1)


class TaskCreateRequest(BaseModel):
    project_id: str
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    topology: str = Field(default="critique", pattern="^(solo|parallel|critique|lead)$")
    isolation_mode: str = Field(default="worktree", pattern="^(worktree|shared)$")
    assigned_agent_id: str | None = None
    max_rounds: int = Field(default=3, ge=1, le=10)
    budget_turns: int = Field(default=20, ge=1, le=200)
    depends_on: list[str] = Field(default_factory=list)


class TaskClaimRequest(BaseModel):
    agent_id: str = Field(min_length=1)


class TaskRequestCritique(BaseModel):
    from_agent: str = Field(min_length=1)
    reviewer_role: str = Field(min_length=1)
    summary: str = Field(min_length=1)


class TaskSubmitCritique(BaseModel):
    reviewer_agent: str = Field(min_length=1)
    verdict: str = Field(pattern="^(approve|request_changes)$")
    comments: str = Field(min_length=1)
    require_human_merge: bool = False


class MessageCreateRequest(BaseModel):
    project_id: str
    from_agent: str = Field(min_length=1)
    body: str = Field(min_length=1)
    task_id: str | None = None
    to_agent: str | None = None
    kind: str = "note"


class HeartbeatTriggerRequest(BaseModel):
    project_id: str
    agent_role: str = Field(min_length=1)
    task_id: str | None = None
    session_id: str | None = None


def _extract_hostname(host_header: str) -> str:
    raw = host_header.strip()
    if raw.startswith("["):
        end = raw.find("]")
        return raw[1:end].lower() if end != -1 else raw.lower()
    return raw.split(":", 1)[0].lower()


def _is_valid_host(host_header: str, allow_test_host: bool) -> bool:
    hostname = _extract_hostname(host_header)
    if hostname in LOOPBACK_HOSTNAMES:
        return True
    return allow_test_host and hostname == "testserver"


def _is_valid_origin(origin_header: str | None, allow_test_host: bool) -> bool:
    if not origin_header:
        return True
    parsed = urlparse(origin_header)
    if parsed.scheme not in ("http", "https", "ws", "wss"):
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname in LOOPBACK_HOSTNAMES:
        return True
    return allow_test_host and hostname == "testserver"


def create_app(
    config: RuntimeConfig,
    db: Database | None = None,
    registry: AdapterRegistry | None = None,
    session_manager: SessionManager | None = None,
    allow_test_host: bool = False,
    web_dist_dir: Path | None = None,
) -> FastAPI:
    """Create the loopback-secured FastAPI application."""
    owns_db = db is None
    database = db or Database(config.db_path)
    custom_adapters = config.data_dir / "adapters.yaml"
    adapter_registry = registry or AdapterRegistry(custom_file=custom_adapters if custom_adapters.exists() else None)
    manager = session_manager or SessionManager(db=database, registry=adapter_registry)
    workflow = WorkflowEngine(db=database, event_sink=manager.emit_event)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        manager.bind_loop(asyncio.get_running_loop())
        try:
            yield
        finally:
            manager.stop_all()
            if owns_db:
                database.close()

    app = FastAPI(title="CloseCode", version=__version__, lifespan=lifespan)
    app.state.config = config
    app.state.db = database
    app.state.registry = adapter_registry
    app.state.manager = manager
    app.state.workflow = workflow

    @app.middleware("http")
    async def loopback_guard(request: Request, call_next: Any) -> Any:
        host_header = request.headers.get("host", "")
        origin_header = request.headers.get("origin")
        if not _is_valid_host(host_header, allow_test_host):
            return JSONResponse({"detail": "Forbidden Host"}, status_code=status.HTTP_403_FORBIDDEN)
        if not _is_valid_origin(origin_header, allow_test_host):
            return JSONResponse({"detail": "Forbidden Origin"}, status_code=status.HTTP_403_FORBIDDEN)
        return await call_next(request)

    def require_bearer(request: Request) -> None:
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
        token = auth[len("Bearer ") :]
        if not hmac.compare_digest(token, config.bearer_token):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid bearer token")

    def verify_ws(websocket: WebSocket) -> bool:
        host_header = websocket.headers.get("host", "")
        origin_header = websocket.headers.get("origin")
        if not _is_valid_host(host_header, allow_test_host):
            return False
        if not _is_valid_origin(origin_header, allow_test_host):
            return False
        token = websocket.query_params.get("token", "")
        if not token:
            auth = websocket.headers.get("authorization", "")
            if auth.startswith("Bearer "):
                token = auth[len("Bearer ") :]
        return bool(token) and hmac.compare_digest(token, config.bearer_token)

    @app.get("/api/health", dependencies=[Depends(require_bearer)])
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": __version__, "host": config.host}

    @app.get("/api/adapters", dependencies=[Depends(require_bearer)])
    def list_adapters() -> list[dict[str, Any]]:
        return [asdict(item) for item in adapter_registry.list_detected()]

    @app.get("/api/projects", dependencies=[Depends(require_bearer)])
    def list_projects() -> list[dict[str, Any]]:
        return database.list_projects()

    @app.post("/api/projects", dependencies=[Depends(require_bearer)], status_code=status.HTTP_201_CREATED)
    def add_project(body: ProjectCreateRequest) -> dict[str, Any]:
        root = Path(body.root_path).expanduser().resolve()
        if not root.exists() or not root.is_dir():
            raise HTTPException(status_code=400, detail=f"Project directory does not exist: {root}")
        git_flag = is_git_repo(root)
        policy_file = root / "closecode.yaml"
        proj = database.add_project(
            name=body.name,
            root_path=root,
            is_git=git_flag,
            goals=body.goals,
            policy_path=str(policy_file) if policy_file.exists() else None,
        )
        database.append_audit(
            actor="user",
            event_type="project_added",
            detail={"name": proj["name"], "root_path": proj["root_path"], "is_git": git_flag},
            project_id=proj["id"],
        )
        return proj

    @app.get("/api/sessions", dependencies=[Depends(require_bearer)])
    def list_sessions(project_id: str | None = None) -> list[dict[str, Any]]:
        return database.list_sessions(project_id=project_id)

    @app.post("/api/sessions", dependencies=[Depends(require_bearer)], status_code=status.HTTP_201_CREATED)
    def spawn_session(body: SessionSpawnRequest) -> dict[str, Any]:
        allowed, reason = workflow.can_schedule(body.adapter)
        if not allowed:
            raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=reason)
        try:
            return manager.spawn_session(
                project_id=body.project_id,
                adapter_name=body.adapter,
                isolation_mode=body.isolation_mode,
                extra_args=body.extra_args,
                rows=body.rows,
                cols=body.cols,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/input", dependencies=[Depends(require_bearer)])
    def send_input(session_id: str, body: SessionInputRequest) -> dict[str, str]:
        try:
            manager.send_input(session_id, body.data)
            return {"status": "sent"}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/sessions/{session_id}/stop", dependencies=[Depends(require_bearer)])
    def stop_session(session_id: str, body: SessionStopRequest | None = None) -> dict[str, Any]:
        cleanup = body.cleanup_worktree if body else False
        updated = manager.stop_session(session_id, cleanup_worktree=cleanup)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Unknown session: {session_id}")
        return updated

    @app.get("/api/sessions/{session_id}/diff", dependencies=[Depends(require_bearer)])
    def session_diff(session_id: str) -> dict[str, str]:
        sess = database.get_session(session_id)
        if sess is None:
            raise HTTPException(status_code=404, detail=f"Unknown session: {session_id}")
        return get_workspace_diff(sess["workdir"])

    @app.get("/api/approvals", dependencies=[Depends(require_bearer)])
    def list_approvals(status_filter: str | None = None) -> list[dict[str, Any]]:
        return database.list_approvals(status=status_filter)

    @app.post("/api/approvals/{approval_id}/decide", dependencies=[Depends(require_bearer)])
    def decide_approval(approval_id: str, body: ApprovalDecisionRequest) -> dict[str, Any]:
        updated = database.decide_approval(approval_id, body.decision)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Approval not found: {approval_id}")
        if body.send_pty_confirm and updated["session_id"]:
            with contextlib.suppress(KeyError):
                manager.send_input(updated["session_id"], "y\r\n" if body.decision == "approved" else "n\r\n")
        if updated["action_type"] in ("merge_task", "critique_escalation"):
            task_id = updated["payload"].get("task_id")
            if isinstance(task_id, str):
                if body.decision == "approved":
                    database.update_task(task_id, status="done")
                    database.unlock_ready_dependents(task_id)
                else:
                    database.update_task(task_id, status="ready")
                manager.emit_event({"type": "task_updated", "task": database.get_task(task_id)})
        database.append_audit(
            actor="user",
            event_type="approval_decided",
            detail={"approval_id": approval_id, "decision": body.decision},
            project_id=updated["project_id"],
            session_id=updated["session_id"],
        )
        return updated

    @app.post("/api/policy/check-command", dependencies=[Depends(require_bearer)])
    def check_command(body: CommandCheckRequest) -> dict[str, Any]:
        project = database.get_project(body.project_id)
        if project is None:
            raise HTTPException(status_code=404, detail=f"Unknown project: {body.project_id}")
        policy = GovernancePolicy.load(
            Path(project["root_path"]),
            Path(project["policy_path"]) if project["policy_path"] else None,
        )
        decision = policy.classify_command(body.command)
        approval = None
        if decision.decision == "ask_human":
            approval = database.create_approval(
                project_id=project["id"],
                session_id=body.session_id,
                action_type="command",
                payload={"command": body.command, "reason": decision.reason},
            )
        return {
            "decision": decision.decision,
            "reason": decision.reason,
            "approval": approval,
        }

    @app.get("/api/audit", dependencies=[Depends(require_bearer)])
    def list_audit(project_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        return database.list_audit(project_id=project_id, limit=min(max(limit, 1), 500))

    # --- Milestone 2: Kanban/DAG Tasks, Critique Bus, Heartbeats ---

    @app.get("/api/tasks", dependencies=[Depends(require_bearer)])
    def list_tasks(project_id: str | None = None, status_filter: str | None = None) -> list[dict[str, Any]]:
        return database.list_tasks(project_id=project_id, status=status_filter)

    @app.post("/api/tasks", dependencies=[Depends(require_bearer)], status_code=status.HTTP_201_CREATED)
    def create_task(body: TaskCreateRequest) -> dict[str, Any]:
        try:
            return workflow.create_task(
                project_id=body.project_id,
                title=body.title,
                description=body.description,
                topology=body.topology,
                isolation_mode=body.isolation_mode,
                assigned_agent_id=body.assigned_agent_id,
                max_rounds=body.max_rounds,
                budget_turns=body.budget_turns,
                depends_on=body.depends_on,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/tasks/{task_id}/claim", dependencies=[Depends(require_bearer)])
    def claim_task(task_id: str, body: TaskClaimRequest) -> dict[str, Any]:
        try:
            return workflow.claim_task(task_id=task_id, agent_id=body.agent_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/tasks/{task_id}/request-critique", dependencies=[Depends(require_bearer)])
    def request_critique(task_id: str, body: TaskRequestCritique) -> dict[str, Any]:
        try:
            return workflow.request_critique(
                task_id=task_id,
                from_agent=body.from_agent,
                reviewer_role=body.reviewer_role,
                summary=body.summary,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/tasks/{task_id}/critique", dependencies=[Depends(require_bearer)])
    def submit_critique(task_id: str, body: TaskSubmitCritique) -> dict[str, Any]:
        try:
            return workflow.submit_critique(
                task_id=task_id,
                reviewer_agent=body.reviewer_agent,
                verdict=body.verdict,
                comments=body.comments,
                require_human_merge=body.require_human_merge,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/messages", dependencies=[Depends(require_bearer)])
    def list_messages(
        project_id: str | None = None,
        task_id: str | None = None,
        to_agent: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        return database.list_messages(
            project_id=project_id,
            task_id=task_id,
            to_agent=to_agent,
            limit=min(max(limit, 1), 500),
        )

    @app.post("/api/messages", dependencies=[Depends(require_bearer)], status_code=status.HTTP_201_CREATED)
    def post_message(body: MessageCreateRequest) -> dict[str, Any]:
        try:
            return workflow.post_message(
                project_id=body.project_id,
                from_agent=body.from_agent,
                body=body.body,
                task_id=body.task_id,
                to_agent=body.to_agent,
                kind=body.kind,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/heartbeats/trigger", dependencies=[Depends(require_bearer)])
    def trigger_heartbeat(body: HeartbeatTriggerRequest) -> dict[str, Any]:
        try:
            brief = workflow.build_heartbeat_brief(
                project_id=body.project_id,
                agent_role=body.agent_role,
                task_id=body.task_id,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        injected = False
        if body.session_id:
            try:
                manager.send_input(body.session_id, brief + "\r\n")
                injected = True
            except KeyError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        manager.emit_event(
            {
                "type": "heartbeat_triggered",
                "project_id": body.project_id,
                "agent_role": body.agent_role,
                "injected": injected,
            }
        )
        return {"brief": brief, "injected": injected}

    @app.websocket("/ws/events")
    async def ws_events(websocket: WebSocket) -> None:
        if not verify_ws(websocket):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        await websocket.accept()
        q = manager.subscribe_events()
        try:
            while True:
                evt = await q.get()
                await websocket.send_json(evt)
        except WebSocketDisconnect:
            pass
        finally:
            manager.unsubscribe_events(q)

    @app.websocket("/ws/pty/{session_id}")
    async def ws_pty(websocket: WebSocket, session_id: str) -> None:
        if not verify_ws(websocket):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        try:
            history, q = manager.subscribe_pty(session_id)
        except KeyError:
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return

        await websocket.accept()
        for chunk in history:
            await websocket.send_json({"type": "pty_output", "session_id": session_id, "data": chunk})

        async def _sender() -> None:
            while True:
                evt = await q.get()
                await websocket.send_json(evt)

        async def _receiver() -> None:
            while True:
                msg = await websocket.receive_json()
                kind = msg.get("type")
                if kind == "input":
                    manager.send_input(session_id, str(msg.get("data", "")))
                elif kind == "resize":
                    rows = int(msg.get("rows", 30))
                    cols = int(msg.get("cols", 120))
                    manager.resize(session_id, rows=rows, cols=cols)

        sender_task = asyncio.create_task(_sender())
        receiver_task = asyncio.create_task(_receiver())
        try:
            done, pending = await asyncio.wait(
                {sender_task, receiver_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in pending:
                t.cancel()
            for t in done:
                with contextlib.suppress(WebSocketDisconnect, asyncio.CancelledError):
                    t.result()
        finally:
            manager.unsubscribe_pty(session_id, q)

    dist = web_dist_dir or (Path(__file__).resolve().parent / "web_dist")
    assets_dir = dist / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="web_assets")

    @app.get("/", include_in_schema=False)
    def index() -> Any:
        index_html = dist / "index.html"
        if index_html.exists():
            return FileResponse(index_html)
        return JSONResponse(
            {
                "app": "CloseCode",
                "message": "Web UI bundle not built yet. Build web/ or launch `closecode tui`.",
            }
        )

    return app
