"""Textual TUI cockpit connected to the local CloseCode FastAPI/WebSocket server."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

import httpx
import websockets
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Button, Footer, Header, Input, ListItem, ListView, RichLog, Select, Static, TabbedContent, TabPane


class CloseCodeTui(App[None]):
    """Keyboard-driven terminal cockpit for managing multi-CLI agent sessions."""

    TITLE = "CloseCode ERP"
    SUB_TITLE = "Local-First Multi-Agent Cockpit"

    CSS = """
    Screen {
        layout: vertical;
    }
    #top-bar {
        height: 3;
        padding: 0 1;
        background: $panel;
        align: left middle;
    }
    #top-bar Select {
        width: 24;
        margin-right: 1;
    }
    #top-bar Button {
        margin-right: 1;
    }
    #main-split {
        height: 1fr;
    }
    #sidebar {
        width: 34;
        border-right: solid $primary-darken-2;
        padding: 0 1;
    }
    .section-title {
        text-style: bold;
        color: $accent;
        margin-top: 1;
    }
    #projects-list {
        height: 10;
        border: solid $surface-lighten-1;
    }
    #sessions-list {
        height: 1fr;
        border: solid $surface-lighten-1;
    }
    #workspace {
        width: 1fr;
        padding: 0 1;
    }
    #pty-log {
        height: 1fr;
        border: solid $surface-lighten-1;
    }
    #pty-input-row {
        height: 3;
        margin-top: 1;
    }
    #pty-input {
        width: 1fr;
    }
    #diff-log, #audit-log {
        height: 1fr;
        border: solid $surface-lighten-1;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("r", "refresh_all", "Refresh"),
        Binding("x", "stop_selected", "Stop Session"),
    ]

    def __init__(self, base_url: str, token: str) -> None:
        super().__init__()
        self.base_url = base_url.rstrip("/")
        self.ws_base = self.base_url.replace("http://", "ws://", 1).replace("https://", "wss://", 1)
        self.token = token
        self.headers = {"Authorization": f"Bearer {token}"}
        self.projects: list[dict[str, Any]] = []
        self.adapters: list[dict[str, Any]] = []
        self.sessions: list[dict[str, Any]] = []
        self.approvals: list[dict[str, Any]] = []
        self.selected_project_id: str | None = None
        self.selected_session_id: str | None = None
        self._pty_ws: Any = None
        self._pty_task: asyncio.Task[None] | None = None
        self._events_task: asyncio.Task[None] | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="top-bar"):
            yield Select([("Loading...", "")], id="adapter-select", allow_blank=False)
            yield Select([("worktree", "worktree"), ("shared", "shared")], id="isolation-select", value="worktree", allow_blank=False)
            yield Button("Spawn Agent", id="btn-spawn", variant="success")
            yield Button("Stop Session", id="btn-stop", variant="error")
            yield Button("Refresh Diff", id="btn-diff", variant="primary")
        with Horizontal(id="main-split"):
            with Vertical(id="sidebar"):
                yield Static("Projects", classes="section-title")
                yield ListView(id="projects-list")
                yield Static("Agent Sessions", classes="section-title")
                yield ListView(id="sessions-list")
            with Vertical(id="workspace"):
                with TabbedContent():
                    with TabPane("Live Terminal", id="tab-pty"):
                        yield RichLog(id="pty-log", highlight=False, markup=False, wrap=True)
                        with Horizontal(id="pty-input-row"):
                            yield Input(placeholder="Send prompt or command to active agent...", id="pty-input")
                            yield Button("Send", id="btn-send", variant="primary")
                    with TabPane("Diff", id="tab-diff"):
                        yield RichLog(id="diff-log", highlight=False, markup=False)
                    with TabPane("Approvals & Audit", id="tab-approvals"):
                        yield Static("No pending approvals", id="approval-banner")
                        with Horizontal(id="approval-actions"):
                            yield Button("Approve Latest", id="btn-approve", variant="success")
                            yield Button("Deny Latest", id="btn-deny", variant="error")
                        yield RichLog(id="audit-log", highlight=False, markup=False)
        yield Footer()

    async def on_mount(self) -> None:
        await self.action_refresh_all()
        self._events_task = asyncio.create_task(self._listen_events())

    async def on_unmount(self) -> None:
        if self._pty_task:
            self._pty_task.cancel()
        if self._events_task:
            self._events_task.cancel()

    async def _api(self, method: str, path: str, json_body: dict[str, Any] | None = None) -> Any:
        async with httpx.AsyncClient(base_url=self.base_url, headers=self.headers, timeout=10.0, trust_env=False) as client:
            resp = await client.request(method, path, json=json_body)
            resp.raise_for_status()
            return resp.json()

    async def action_refresh_all(self) -> None:
        with contextlib.suppress(Exception):
            self.projects = await self._api("GET", "/api/projects")
            self.adapters = await self._api("GET", "/api/adapters")
            self.sessions = await self._api("GET", "/api/sessions")
            self.approvals = await self._api("GET", "/api/approvals?status_filter=pending")
            audits = await self._api("GET", "/api/audit?limit=40")

            adapter_opts = [
                (f"{a['name']} ({'ok' if a['available'] else 'missing'})", a["name"])
                for a in self.adapters
            ]
            if adapter_opts:
                sel = self.query_one("#adapter-select", Select)
                sel.set_options(adapter_opts)

            proj_lv = self.query_one("#projects-list", ListView)
            await proj_lv.clear()
            for p in self.projects:
                tag = "[git]" if p["is_git"] else "[dir]"
                await proj_lv.append(ListItem(Static(f"{tag} {p['name']}"), id=f"proj-{p['id']}"))
            if self.projects and self.selected_project_id is None:
                self.selected_project_id = self.projects[0]["id"]

            sess_lv = self.query_one("#sessions-list", ListView)
            await sess_lv.clear()
            for s in self.sessions:
                label = f"[{s['status']}] {s['adapter_type']} ({s['isolation_mode']})"
                await sess_lv.append(ListItem(Static(label), id=f"sess-{s['id']}"))

            banner = self.query_one("#approval-banner", Static)
            if self.approvals:
                top = self.approvals[0]
                banner.update(f"Pending ({len(self.approvals)}): [{top['action_type']}] {json.dumps(top['payload'])}")
            else:
                banner.update("No pending approvals")

            audit_log = self.query_one("#audit-log", RichLog)
            audit_log.clear()
            for entry in audits:
                audit_log.write(f"{entry['created_at']} | {entry['actor']} | {entry['event_type']} | {json.dumps(entry['detail'])}")

    async def _listen_events(self) -> None:
        ws_url = f"{self.ws_base}/ws/events?token={self.token}"
        while True:
            try:
                async with websockets.connect(ws_url, proxy=None) as ws:
                    async for raw in ws:
                        _ = json.loads(raw)
                        await self.action_refresh_all()
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(1.5)

    async def _attach_pty(self, session_id: str) -> None:
        if self._pty_task:
            self._pty_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._pty_task
        self.selected_session_id = session_id
        pty_log = self.query_one("#pty-log", RichLog)
        pty_log.clear()

        async def _pump() -> None:
            ws_url = f"{self.ws_base}/ws/pty/{session_id}?token={self.token}"
            try:
                async with websockets.connect(ws_url, proxy=None) as ws:
                    self._pty_ws = ws
                    async for raw in ws:
                        evt = json.loads(raw)
                        if evt.get("type") == "pty_output":
                            pty_log.write(Text.from_ansi(evt.get("data", "")))
                        elif evt.get("type") == "pty_exit":
                            pty_log.write(f"[session exited: {evt.get('status')}]")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                pty_log.write(f"[disconnected: {exc}]")
            finally:
                self._pty_ws = None

        self._pty_task = asyncio.create_task(_pump())

    async def on_list_view_selected(self, event: ListView.Selected) -> None:
        item_id = event.item.id or ""
        if item_id.startswith("proj-"):
            self.selected_project_id = item_id[len("proj-") :]
        elif item_id.startswith("sess-"):
            sess_id = item_id[len("sess-") :]
            await self._attach_pty(sess_id)
            await self._refresh_diff(sess_id)

    async def _refresh_diff(self, session_id: str) -> None:
        diff_log = self.query_one("#diff-log", RichLog)
        diff_log.clear()
        with contextlib.suppress(Exception):
            data = await self._api("GET", f"/api/sessions/{session_id}/diff")
            diff_log.write(data.get("status") or "(clean)")
            if data.get("diff"):
                diff_log.write(data["diff"])

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        btn = event.button.id
        if btn == "btn-spawn":
            await self._spawn_selected()
        elif btn == "btn-stop":
            await self.action_stop_selected()
        elif btn == "btn-diff" and self.selected_session_id:
            await self._refresh_diff(self.selected_session_id)
        elif btn == "btn-send":
            await self._send_input_box()
        elif btn == "btn-approve" and self.approvals:
            await self._decide_latest("approved")
        elif btn == "btn-deny" and self.approvals:
            await self._decide_latest("denied")

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "pty-input":
            await self._send_input_box()

    async def _spawn_selected(self) -> None:
        if not self.selected_project_id:
            return
        adapter = self.query_one("#adapter-select", Select).value
        isolation = self.query_one("#isolation-select", Select).value
        if not adapter:
            return
        try:
            sess = await self._api(
                "POST",
                "/api/sessions",
                {
                    "project_id": self.selected_project_id,
                    "adapter": str(adapter),
                    "isolation_mode": str(isolation),
                },
            )
            await self.action_refresh_all()
            await self._attach_pty(sess["id"])
        except Exception as exc:
            self.query_one("#pty-log", RichLog).write(f"[spawn error: {exc}]")

    async def action_stop_selected(self) -> None:
        if not self.selected_session_id:
            return
        with contextlib.suppress(Exception):
            await self._api("POST", f"/api/sessions/{self.selected_session_id}/stop", {"cleanup_worktree": False})
            await self.action_refresh_all()

    async def _send_input_box(self) -> None:
        if not self.selected_session_id:
            return
        inp = self.query_one("#pty-input", Input)
        text = inp.value
        inp.value = ""
        payload = text + "\r\n"
        if self._pty_ws is not None:
            with contextlib.suppress(Exception):
                await self._pty_ws.send(json.dumps({"type": "input", "data": payload}))
                return
        with contextlib.suppress(Exception):
            await self._api("POST", f"/api/sessions/{self.selected_session_id}/input", {"data": payload})

    async def _decide_latest(self, decision: str) -> None:
        top = self.approvals[0]
        with contextlib.suppress(Exception):
            await self._api(
                "POST",
                f"/api/approvals/{top['id']}/decide",
                {"decision": decision, "send_pty_confirm": top["action_type"] == "cli_prompt"},
            )
            await self.action_refresh_all()
