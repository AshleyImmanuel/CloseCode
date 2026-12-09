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
    #diff-log, #audit-log, #bus-log, #ledger-log, #portfolio-log {
        height: 1fr;
        border: solid $surface-lighten-1;
    }
    #mem-search-row {
        height: 3;
        margin-bottom: 1;
    }
    #mem-query-input {
        width: 1fr;
        margin-right: 1;
    }
    #tasks-list {
        height: 1fr;
        border: solid $surface-lighten-1;
    }
    #task-form, #task-actions, #bus-form {
        height: 3;
        margin-bottom: 1;
    }
    #task-title-input, #bus-body-input {
        width: 1fr;
        margin-right: 1;
    }
    #task-topo-select {
        width: 18;
        margin-right: 1;
    }
    #bus-to-input {
        width: 20;
        margin-right: 1;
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
        self.tasks: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = []
        self.approvals: list[dict[str, Any]] = []
        self.selected_project_id: str | None = None
        self.selected_session_id: str | None = None
        self.selected_task_id: str | None = None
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
                    with TabPane("Kanban & DAG", id="tab-kanban"):
                        with Horizontal(id="task-form"):
                            yield Input(placeholder="New task title...", id="task-title-input")
                            yield Select(
                                [("critique", "critique"), ("solo", "solo"), ("parallel", "parallel"), ("lead", "lead")],
                                id="task-topo-select",
                                value="critique",
                                allow_blank=False,
                            )
                            yield Button("Add Task", id="btn-add-task", variant="success")
                        yield ListView(id="tasks-list")
                        with Horizontal(id="task-actions"):
                            yield Button("Claim", id="btn-task-claim", variant="primary")
                            yield Button("Req Critique", id="btn-task-req", variant="warning")
                            yield Button("Approve", id="btn-task-approve", variant="success")
                            yield Button("Req Changes", id="btn-task-changes", variant="error")
                            yield Button("Heartbeat", id="btn-task-hb", variant="default")
                    with TabPane("Critique Bus", id="tab-bus"):
                        yield RichLog(id="bus-log", highlight=False, markup=False, wrap=True)
                        with Horizontal(id="bus-form"):
                            yield Input(placeholder="@to (optional)", id="bus-to-input")
                            yield Input(placeholder="Post note or critique to teammates...", id="bus-body-input")
                            yield Button("Post", id="btn-bus-post", variant="primary")
                    with TabPane("Diff", id="tab-diff"):
                        yield RichLog(id="diff-log", highlight=False, markup=False)
                    with TabPane("Token Ledger", id="tab-ledger"):
                        yield Static("Loading ledger...", id="ledger-banner")
                        with Horizontal(id="ledger-actions"):
                            yield Button("Clear Selected Adapter Cooldown", id="btn-clear-cooldown", variant="warning")
                        yield RichLog(id="ledger-log", highlight=False, markup=False)
                    with TabPane("Portfolio & Memory", id="tab-portfolio"):
                        with Horizontal(id="mem-search-row"):
                            yield Input(placeholder="Search FTS5 memory & distilled skills...", id="mem-query-input")
                            yield Button("Search", id="btn-mem-search", variant="primary")
                            yield Button("Save Checkpoint", id="btn-checkpoint-save", variant="success")
                        yield RichLog(id="portfolio-log", highlight=False, markup=False, wrap=True)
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
            if self.projects and self.selected_project_id is None:
                self.selected_project_id = self.projects[0]["id"]
            task_q = f"?project_id={self.selected_project_id}" if self.selected_project_id else ""
            self.tasks = await self._api("GET", f"/api/tasks{task_q}")
            self.messages = await self._api("GET", f"/api/messages{task_q}")
            ledger_summary = await self._api("GET", f"/api/ledger/summary{task_q}")
            portfolio = await self._api("GET", "/api/portfolio")
            memories = await self._api("GET", "/api/memory?limit=10")
            skills = await self._api("GET", "/api/skills?limit=10")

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

            tasks_lv = self.query_one("#tasks-list", ListView)
            await tasks_lv.clear()
            for t in self.tasks:
                deps = len(t.get("depends_on") or [])
                owner = t.get("assigned_agent_id") or "-"
                line = f"[{t['status']}] {t['title']} ({t['topology']} | {owner} | r{t['critique_round']}/{t['max_rounds']} | deps:{deps})"
                await tasks_lv.append(ListItem(Static(line), id=f"task-{t['id']}"))

            bus_log = self.query_one("#bus-log", RichLog)
            bus_log.clear()
            for m in self.messages:
                target = f" -> @{m['to_agent']}" if m.get("to_agent") else ""
                bus_log.write(f"[{m['kind']}] {m['from_agent']}{target}: {m['body']}")

            totals = ledger_summary.get("totals") or {}
            retoken = ledger_summary.get("retoken") or {}
            self.query_one("#ledger-banner", Static).update(
                f"Turns: {totals.get('turns', 0)} | In: {totals.get('est_input_tokens', 0)} | "
                f"Out: {totals.get('est_output_tokens', 0)} | Saved: {totals.get('saved_tokens', 0)} | "
                f"ReToken: {retoken.get('mode', 'builtin_compactor')}"
            )
            ledger_log = self.query_one("#ledger-log", RichLog)
            ledger_log.clear()
            for q in ledger_summary.get("adapters_quota", []):
                ledger_log.write(
                    f"[quota] {q['adapter']}: available={q['available']} cooldown={q['on_cooldown']} until={q.get('cooldown_until') or '-'}"
                )
            for row in ledger_summary.get("by_agent", []):
                ledger_log.write(
                    f"[usage] {row['agent_id']}: turns={row['turns']} in={row['est_input_tokens']} saved={row['saved_tokens']}"
                )

            port_log = self.query_one("#portfolio-log", RichLog)
            port_log.clear()
            for item in portfolio:
                p = item["project"]
                u = item["usage"]
                port_log.write(
                    f"[project] {p['name']} | active={item['active_sessions']} | tasks={item['task_counts']} | "
                    f"turns={u['turns']} saved={u['saved_tokens']} | memories={item['memory_count']}"
                )
            for s in skills:
                port_log.write(f"[skill v{s['verified_count']}] {s['title']}: {s['body_compressed'][:160]}")
            for m in memories:
                port_log.write(f"[mem:{m['scope']}/{m['kind']}] {m['title']}: {m['body_compressed'][:160]}")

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
            await self.action_refresh_all()
        elif item_id.startswith("sess-"):
            sess_id = item_id[len("sess-") :]
            await self._attach_pty(sess_id)
            await self._refresh_diff(sess_id)
        elif item_id.startswith("task-"):
            self.selected_task_id = item_id[len("task-") :]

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
        elif btn == "btn-add-task":
            await self._create_task()
        elif btn == "btn-task-claim" and self.selected_task_id:
            await self._claim_selected_task()
        elif btn == "btn-task-req" and self.selected_task_id:
            await self._request_task_critique()
        elif btn == "btn-task-approve" and self.selected_task_id:
            await self._submit_task_critique("approve")
        elif btn == "btn-task-changes" and self.selected_task_id:
            await self._submit_task_critique("request_changes")
        elif btn == "btn-task-hb" and self.selected_project_id:
            await self._trigger_heartbeat()
        elif btn == "btn-bus-post":
            await self._post_bus_message()
        elif btn == "btn-clear-cooldown":
            await self._clear_selected_cooldown()
        elif btn == "btn-mem-search":
            await self._search_memory()
        elif btn == "btn-checkpoint-save":
            await self._save_checkpoint()

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "pty-input":
            await self._send_input_box()
        elif event.input.id == "task-title-input":
            await self._create_task()
        elif event.input.id == "bus-body-input":
            await self._post_bus_message()
        elif event.input.id == "mem-query-input":
            await self._search_memory()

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

    async def _create_task(self) -> None:
        if not self.selected_project_id:
            return
        title_inp = self.query_one("#task-title-input", Input)
        title = title_inp.value.strip()
        if not title:
            return
        topo = str(self.query_one("#task-topo-select", Select).value or "critique")
        title_inp.value = ""
        with contextlib.suppress(Exception):
            created = await self._api(
                "POST",
                "/api/tasks",
                {"project_id": self.selected_project_id, "title": title, "topology": topo},
            )
            self.selected_task_id = created["id"]
            await self.action_refresh_all()

    async def _claim_selected_task(self) -> None:
        adapter = str(self.query_one("#adapter-select", Select).value or "claude")
        with contextlib.suppress(Exception):
            await self._api("POST", f"/api/tasks/{self.selected_task_id}/claim", {"agent_id": adapter})
            await self.action_refresh_all()

    async def _request_task_critique(self) -> None:
        adapter = str(self.query_one("#adapter-select", Select).value or "codex")
        with contextlib.suppress(Exception):
            await self._api(
                "POST",
                f"/api/tasks/{self.selected_task_id}/request-critique",
                {"from_agent": adapter, "reviewer_role": "claude", "summary": "Ready for peer review"},
            )
            await self.action_refresh_all()

    async def _submit_task_critique(self, verdict: str) -> None:
        with contextlib.suppress(Exception):
            await self._api(
                "POST",
                f"/api/tasks/{self.selected_task_id}/critique",
                {
                    "reviewer_agent": "reviewer",
                    "verdict": verdict,
                    "comments": "Approved in TUI" if verdict == "approve" else "Changes requested in TUI",
                },
            )
            await self.action_refresh_all()

    async def _trigger_heartbeat(self) -> None:
        adapter = str(self.query_one("#adapter-select", Select).value or "claude")
        with contextlib.suppress(Exception):
            res = await self._api(
                "POST",
                "/api/heartbeats/trigger",
                {
                    "project_id": self.selected_project_id,
                    "agent_role": adapter,
                    "task_id": self.selected_task_id,
                    "session_id": self.selected_session_id,
                },
            )
            self.query_one("#bus-log", RichLog).write(f"[heartbeat] injected={res['injected']}\n{res['brief']}")

    async def _post_bus_message(self) -> None:
        if not self.selected_project_id:
            return
        to_inp = self.query_one("#bus-to-input", Input)
        body_inp = self.query_one("#bus-body-input", Input)
        body = body_inp.value.strip()
        if not body:
            return
        to_agent = to_inp.value.strip().lstrip("@") or None
        body_inp.value = ""
        with contextlib.suppress(Exception):
            await self._api(
                "POST",
                "/api/messages",
                {
                    "project_id": self.selected_project_id,
                    "from_agent": "human",
                    "to_agent": to_agent,
                    "task_id": self.selected_task_id,
                    "body": body,
                    "kind": "note",
                },
            )
            await self.action_refresh_all()

    async def _clear_selected_cooldown(self) -> None:
        adapter = str(self.query_one("#adapter-select", Select).value or "claude")
        with contextlib.suppress(Exception):
            await self._api("POST", "/api/quota/clear", {"adapter_type": adapter})
            await self.action_refresh_all()

    async def _search_memory(self) -> None:
        q = self.query_one("#mem-query-input", Input).value.strip()
        port_log = self.query_one("#portfolio-log", RichLog)
        port_log.clear()
        with contextlib.suppress(Exception):
            mems = await self._api("GET", f"/api/memory?query={q}&limit=15")
            skls = await self._api("GET", f"/api/skills?query={q}&limit=15")
            for s in skls:
                port_log.write(f"[skill v{s['verified_count']}] {s['title']}: {s['body_compressed']}")
            for m in mems:
                port_log.write(f"[mem:{m['scope']}/{m['kind']}] {m['title']}: {m['body_compressed']}")

    async def _save_checkpoint(self) -> None:
        with contextlib.suppress(Exception):
            snap = await self._api("POST", "/api/checkpoints/save", {})
            self.query_one("#portfolio-log", RichLog).write(f"[checkpoint saved] {snap['saved_at']}")
