# Milestone 1 Implementation Plan — Core Runtime, CLI Adapters, Worktrees, Policy & Dual UI

**Spec:** `docs/superpowers/specs/2026-12-09-closecode-erp-design.md`  
**Target:** Native Windows (Python 3.13 + `uv`, `pywinpty`, FastAPI, SQLite WAL, Textual TUI, thin React + `xterm.js` Web UI)  
**Scope:** Milestone 1 only (foundation runnable end-to-end; Milestones 2–4 build cleanly on top).

---

## 1. Repository Layout

```text
CloseCode/
  .gitignore
  pyproject.toml
  README.md
  src/closecode/
    __init__.py
    config.py              # Loopback config, bearer token, data paths, secret redactor
    db.py                  # SQLite WAL + FTS5 schema & typed repositories
    policy.py              # closecode.yaml loader, path/command guardrails, approval queue
    worktree.py            # Git worktree create/diff/remove + shared advisory locks
    adapters/
      __init__.py
      base.py              # BaseCliAdapter, AgentState enum, ConPTY session handle
      registry.py          # Detects claude, codex, agy + custom adapters.yaml entries
      builtin.py           # Concrete adapters for claude.exe, codex.exe, agy.exe
    session_manager.py     # Manages active ConPTY sessions, state updates, process cleanup
    server.py              # 127.0.0.1 FastAPI REST + WebSocket server (Host/Origin/token auth)
    cli.py                 # `closecode` CLI (start, stop, status, tui, web, project)
    tui/
      __init__.py
      app.py               # Textual TUI cockpit (projects, agents, live PTY pane, approvals)
    web_dist/              # Built static React + xterm.js assets served by FastAPI
  web/                     # Thin React + Vite + xterm.js presentation source
    package.json
    index.html
    src/
      main.tsx
      App.tsx
      TerminalPane.tsx
      ApprovalsPanel.tsx
  tests/
    test_config_redaction.py
    test_db.py
    test_policy.py
    test_worktree.py
    test_adapters_pty.py
    test_server_security.py
```

---

## 2. Ordered Implementation Steps

### Step 1: Project Scaffold & Security Config
- Add `.gitignore` (exclude `.venv/`, `__pycache__/`, `.closecode/`, `.wake/`, `node_modules/`, `.env*`).
- Create `pyproject.toml` using `uv` (`python >= 3.13`): `fastapi`, `uvicorn[standard]`, `pydantic`, `pyyaml`, `pywinpty`, `textual`, `typer`, `httpx`, `websockets`; dev deps `pytest`, `pytest-asyncio`.
- Implement `src/closecode/config.py`:
  - `RuntimeConfig` binding strictly to `127.0.0.1`, storing runtime state (`port`, `pid`, `token`) in `%LOCALAPPDATA%/CloseCode/runtime.json` (or `.closecode/runtime.json` override for tests).
  - Regex-based `redact_secrets(text)` masking common key/token/env patterns before persistence.

### Step 2: SQLite WAL Schema & Repository Layer
- Implement `src/closecode/db.py`:
  - Enable `PRAGMA journal_mode=WAL;`, `PRAGMA foreign_keys=ON;`, `PRAGMA busy_timeout=5000;`.
  - Create Milestone 1 tables (`projects`, `agents`, `sessions`, `approvals`, `audit_logs`) plus forward-compatible Milestone 2–4 tables (`tasks`, `task_dependencies`, `messages`, `usage_ledger`, `memory_entries`, `memory_fts`, `skills`, `skills_fts`).
  - Provide clean repository methods with parameterized queries only.
- Verify with `tests/test_db.py`.

### Step 3: NemoClaw-Style Governance (`closecode.yaml`)
- Implement `src/closecode/policy.py`:
  - Parse `closecode.yaml` (with safe defaults if missing).
  - Path validator: resolves symlinks/relative paths and denies `.env*`, key files, and paths outside the assigned project/worktree unless explicitly allowed.
  - Command classifier: returns `allow`, `ask_human`, or `deny` for shell/git actions.
  - Approval workflow helper: persists pending `approvals` rows and emits events when human resolution (`approved` / `denied`) occurs.
- Verify with `tests/test_policy.py`.

### Step 4: Git Worktree & Workspace Manager
- Implement `src/closecode/worktree.py`:
  - Detect Git repo root vs plain folder.
  - Create isolated worktrees at `<project>/.closecode/worktrees/<session-id>/` on branch `closecode/<session-id>`.
  - Compute git status & unified diff for review, and cleanly prune/remove worktrees on teardown.
  - Advisory write-lock tracker for `shared` isolation mode.
- Verify with `tests/test_worktree.py` against temporary Git repositories.

### Step 5: CLI Adapters & ConPTY Session Manager
- Implement `src/closecode/adapters/base.py`, `builtin.py`, `registry.py`:
  - Auto-detect `claude`, `codex`, `agy` via `shutil.which` + load custom CLI definitions from `adapters.yaml`.
  - Spawn Windows ConPTY via `pywinpty.PtyProcess` inside scrubbed environment (`env_isolation` keeps CLI auth profiles while stripping unrelated host secrets).
- Implement `src/closecode/session_manager.py`:
  - Broadcast PTY output chunks to subscribed WebSocket listeners.
  - Accept keyboard input from TUI or Web UI, track agent state (`idle`, `working`, `waiting_approval`, `rate_limited`, `errored`, `stopped`), and terminate child process trees cleanly on stop.
- Verify with `tests/test_adapters_pty.py` using scripted fake Python CLI processes (no live LLM calls needed in tests).

### Step 6: Loopback FastAPI Server & WebSocket Hub
- Implement `src/closecode/server.py`:
  - Middleware rejecting non-loopback `Host` / non-matching `Origin` headers and requiring `Authorization: Bearer <token>` (or `?token=` for WebSocket upgrade).
  - REST endpoints: `/api/health`, `/api/projects`, `/api/adapters`, `/api/sessions` (spawn/stop/diff), `/api/approvals` (approve/deny), `/api/audit`.
  - WebSockets: `/ws/events` (state/approval stream) and `/ws/pty/{session_id}` (bidirectional raw terminal stream).
  - Serve static `web_dist/` bundle at `/`.
- Verify with `tests/test_server_security.py`.

### Step 7: Textual TUI, Thin Web UI & `closecode` CLI
- Implement `src/closecode/tui/app.py`:
  - Project list, active agent sessions, embedded live terminal widget, spawn modal (`claude` / `codex` / `agy`, `worktree` vs `shared`), and approval prompt bar.
- Implement `web/` (`React` + `Vite` + `xterm.js`) and build into `src/closecode/web_dist/`:
  - Multi-project selector, active sessions grid with live `xterm.js` panes, diff viewer, and approval queue.
- Implement `src/closecode/cli.py`:
  - `closecode start`, `closecode stop`, `closecode status`, `closecode tui` (auto-starts local server if needed), `closecode web` (auto-starts server and opens `http://127.0.0.1:<port>/#token=...`), `closecode project add <path>`.

---

## 3. Milestone 1 Exit Criteria

1. `uv run pytest` passes 100% across config/redaction, SQLite WAL, `closecode.yaml` policy, Git worktree isolation, scripted ConPTY adapter streaming, and loopback security tests.
2. Launching `closecode web` and `closecode tui` simultaneously connects both UIs to the same live `claude` / `codex` / `agy` session on Windows without API keys.
3. Two agents launched in `worktree` mode on the same project edit separate branches concurrently with zero file collisions and produce inspectable diffs.
