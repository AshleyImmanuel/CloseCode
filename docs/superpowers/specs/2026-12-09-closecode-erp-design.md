# CloseCode — Local-First Agentic Workflow ERP Architecture Spec

**Date:** 2026-12-09  
**Target OS:** Windows-native (Python 3.13 + `uv`, ConPTY via `pywinpty`)  
**License Target:** Open Source (MIT)  
**Design Posture:** 100% local, zero telemetry, zero external API keys, SQLite (WAL + FTS5)

---

## 1. Purpose & Core Principles

CloseCode is a local-first, open-source Agentic Workflow ERP platform for orchestrating multiple CLI-based AI coding agents (`claude.exe`, `codex.exe`, `agy.exe`, and user-defined CLIs) using their existing local CLI authentications.

It enables a single developer to:
1. Run agents across **multiple projects simultaneously**.
2. Run **multiple agents on the same project** from different angles (architect, builder, critic, tester) without file collisions.
3. Let agents **see each other's work, exchange critiques, and correct each other's mistakes** via a shared Kanban board, `@mention` inbox, and local MCP server.
4. Optimize token and subscription quota usage across all agents via **ReToken** (`AshleyImmanuel/ReToken`) and **Caveman** prompt/memory compression.
5. Operate from both a **Textual TUI** and a **React + `xterm.js` Web ERP Dashboard** backed by a single on-demand Python local server.

---

## 2. Privacy & Local-Only Security Model

Privacy is a first-class architectural constraint:
- **Zero Telemetry & Zero Cloud Relay:** CloseCode makes zero outbound network calls of its own (only the wrapped user-authenticated CLIs communicate with their configured providers when executing tasks).
- **Loopback-Only Binding:** The local server binds strictly to `127.0.0.1` on an ephemeral or configured local port. All HTTP/WebSocket endpoints validate `Host` and `Origin` headers to block DNS-rebinding and cross-site WebSocket hijacking, and require a per-session local bearer token generated at startup.
- **No Credential Custody:** CloseCode never prompts for, stores, or proxies LLM API keys. Wrapped CLIs run with their native local login profiles.
- **Local Data Ownership:** All state, diffs, critique threads, memory, distilled skills, and audit logs live locally in SQLite (`.closecode/closecode.db` or `%LOCALAPPDATA%/CloseCode/closecode.db`).
- **Secret Redaction:** Output streams, memory digests, and audit logs pass through a regex secret-redaction filter before persistence so accidental `.env`/token prints are masked on disk.

---

## 3. System Architecture & Stack

```text
  [ Textual TUI (Python) ]        [ Web ERP (React + xterm.js) ]
             \                                 /
              +--- Localhost WebSocket/REST --+
             (127.0.0.1 + session token + Origin check)
                              |
       +----------------------------------------------+
       |     CloseCode Server (Python 3.13 + FastAPI) |
       |                                              |
       |  1. Portfolio & Project Registry             |
       |  2. Workflow Engine (Kanban, DAG, Heartbeat) |
       |  3. Inter-Agent Bus + Local MCP Server       |
       |  4. Resource/Token/Quota ERP Ledger          |
       |  5. Hermes 2-Tier Memory + Skill Distiller   |
       |  6. Governance Guard + Git Worktree Manager  |
       |  7. CLI Adapter Pool (pywinpty ConPTY)       |
       +----------------------------------------------+
             |                |               |
      [ReToken Proxy]   [claude.exe]     [codex.exe] / [agy.exe]
```

### Technology Choices
- **Control Plane & AI Core:** Python 3.13 (`uv`), `FastAPI` + `uvicorn`, `pydantic`, `pyyaml`.
- **Storage:** Built-in `sqlite3` in **WAL mode** with **FTS5** full-text search (single-file local database; zero external database daemon).
- **Terminal Multiplexing (Windows-native):** `pywinpty` (ConPTY) for interactive PTY sessions + `asyncio` subprocess pipes for managed non-interactive turns.
- **Inter-Agent Protocol:** Official Python `mcp` SDK exposing CloseCode tools to any wrapped CLI.
- **TUI:** Python `textual` sharing typed schemas and WebSocket/REST client with the server.
- **Web ERP UI:** Thin `React` + `Vite` + `xterm.js` static bundle served by FastAPI. All orchestration, memory, and workflow logic remains in Python.
- **Token Optimization:** Managed `ReToken` (`AshleyImmanuel/ReToken`) Rust binary proxy + Python `Caveman` compressor module.
- **Server Lifecycle:** Running `closecode tui` or `closecode web` auto-starts the local server if not already running; closing a UI leaves active agent sessions alive until `closecode stop` or explicit shutdown.

---

## 4. Detailed Subsystem Design

### 4.1 Portfolio & Project Registry
- Supports any number of local project directories (Git repositories or plain folders).
- Each project stores:
  - `id`, `name`, `root_path`, `is_git`, `goals` (high-level objectives), `default_topology`, `policy_path` (`closecode.yaml`), and `budget_limits`.
- Global Portfolio Scheduler coordinates agent execution across all active projects concurrently, enforcing `max_concurrent_agents` (global and per-CLI) so multi-project workloads run simultaneously without thrashing CPU or subscription quotas.

### 4.2 CLI Adapter Layer (`BaseCliAdapter`)
Adapters wrap installed local binaries (`claude.exe`, `codex.exe`, `agy.exe`, and custom CLIs declared in `adapters.yaml`) behind a unified contract:
- `detect()` — Verifies binary availability on `PATH` and checks local login readiness.
- `spawn_interactive(cwd, env, policy)` — Opens a Windows ConPTY via `pywinpty`, streaming raw terminal I/O to both Textual TUI and Web `xterm.js` with live human keyboard takeover.
- `run_turn(prompt, cwd, mcp_config, timeout)` — Dispatches a structured prompt turn (including MCP server config and heartbeat context) and captures exit code, stdout digest, and changed files.
- `stop()` — Cleanly terminates the Windows child process tree (`taskkill /T /F` fallback) without orphan processes.
- **Unified Agent States:** `idle`, `working`, `waiting_approval`, `rate_limited`, `errored`, `stopped`.

### 4.3 Workspace Isolation & Git Worktree Manager
- **Isolation Modes (configurable per task/workflow):**
  - `worktree` (default for parallel coding): Creates `.closecode/worktrees/<project-slug>/<task-id>-<agent>/` on a dedicated branch so multiple CLIs build on the same repository simultaneously with zero file collisions.
  - `shared` (for peer critique, QA runs, or non-Git directories): Executes in the main project path with advisory file-write locks or read-only reviewer mode.
- **Diff & Landing Pipeline:** Completed worktree tasks generate a git diff attached to the Kanban card. A Critic agent reviews the diff first; once approved, merging to the target branch requires either human approval (default) or an explicit `auto_merge_on_critic_pass` policy flag.

### 4.4 NemoClaw-Style Governance (`closecode.yaml`)
Declarative YAML policy evaluated at project and agent-role levels:
- `paths.allow` / `paths.deny`: Protects `.env`, private keys, credential stores, and directories outside the assigned project/worktree.
- `commands.allow` / `commands.ask_human` / `commands.deny`: Gates destructive or irreversible commands (`git push`, `rm -rf`, database migrations, system installs) behind a TUI/Web approval queue.
- `env_isolation`: Strips unrelated host environment variables while preserving only the variables/profiles required by the target CLI's local login.
- `audit_log`: Records every task dispatch, policy check, human approval/denial, and merge event in SQLite.

### 4.5 Workflow & Collaboration Engine
- **Arbitrary Composable Topologies:**
  - *Solo:* Single CLI executes a task end-to-end.
  - *Parallel Fan-Out:* Independent DAG subtasks run concurrently across worktrees and/or across multiple projects.
  - *Peer Critique Loop:* Builder completes diff -> Reviewer CLI inspects diff and posts structured critique -> Builder fixes -> repeats up to `max_rounds` (default `3`), escalating to human if unresolved.
  - *Lead + Specialists:* A Lead role decomposes a project goal into Kanban DAG tasks, assigns specialists (`claude`, `codex`, `agy`), and validates final integration.
- **Kanban & Dependency DAG:**
  - States: `backlog`, `ready`, `in_progress`, `critique`, `waiting_approval`, `done`, `failed`.
  - Tasks declare `depends_on` task IDs; finishing upstream tasks automatically moves blocked downstream tasks to `ready`.
- **Inter-Agent Message Bus & Local MCP Server:**
  - CloseCode serves a local MCP endpoint attached to agent runs with tools:
    - `closecode_read_board(project_id)`
    - `closecode_claim_task(task_id)`
    - `closecode_post_message(project_id, thread_id, to_agent, body, refs)`
    - `closecode_request_critique(task_id, reviewer_role, diff_summary)`
    - `closecode_submit_fix(task_id, summary)`
    - `closecode_search_memory(query, scope)`
  - Agents see sibling task statuses, diffs, and `@mention` messages directly, enabling genuine cross-CLI critique and error correction.
- **Paperclip-Style Heartbeats & Schedules:**
  - Periodic or event-driven wakeups launch fresh, compact turns injecting only: role identity, current task slice, unread `@mentions`, and relevant FTS5 memory snippets—preventing context bloat in long-running projects.

### 4.6 Resource, Token & Quota ERP Ledger (`ReToken` + `Caveman`)
- **Layer 1 — Runtime Proxy (`ReToken`):**
  - Integrates `AshleyImmanuel/ReToken` as a managed local subprocess/proxy when installed (with graceful degradation if the binary is absent).
  - Compresses verbose build/test command outputs, aligns prompt caching, and allows agents to recover omitted lines via MCP rather than re-reading whole files/logs.
- **Layer 2 — Prompt & Memory Compression (`Caveman`):**
  - Compresses system briefs, heartbeat payloads, task handoffs, and distilled memory files using terse structured phrasing while keeping code blocks, file paths, commands, numbers, and error strings verbatim.
- **ERP Budgets & Hard Stops:**
  - Tracks turn count, active duration, estimated tokens, and `ReToken` savings per project, workflow, task, and CLI adapter.
  - Configurable soft warning (default `80%` of budget) and automatic hard stop (`100%` of budget) pausing execution for human override.
- **Quota-Aware Fallback Routing:**
  - Detects rate-limit/quota exhaustion signatures from any CLI, sets that CLI to `rate_limited` with an exponential/parsed cooldown timer, and optionally reroutes eligible `ready` tasks to an alternate configured CLI per task policy.

### 4.7 Hermes-Style 2-Tier Memory & Distilled Skills
- **Tier 1 — Ephemeral Run Context:** Bound to a single task execution turn; summarized into a compact handoff digest and discarded when the turn ends.
- **Tier 2 — Persistent SQLite + FTS5 Knowledge Base:**
  - *Project Memory:* Architecture decisions, module maps, bug root causes, and critique lessons scoped to a project.
  - *Cross-Project Recall:* User coding preferences, environment quirks, and reusable patterns searchable across all projects.
  - *Distilled Procedural Skills:* When a multi-round bug or workflow succeeds and passes verification, a distiller creates a compact skill markdown record in `.closecode/skills/<slug>.md` indexed in FTS5 so future agents retrieve proven fixes via `closecode_search_memory`.
- **Compaction & Crash Checkpoints:** Periodic state snapshots (`.closecode/checkpoints/`) preserve active Kanban/DAG state and branch pointers for clean recovery after restarts.

### 4.8 Dual Cockpit UI (Textual TUI + React Web ERP)
Both interfaces consume the same WebSocket event stream and REST API:
- **Portfolio Overview:** Multi-project grid showing active agents, health, progress, and budget utilization.
- **Kanban & DAG View:** Task columns, dependency links, topology presets, and live status badges.
- **Live Terminal Multiplexer:** Split-pane interactive ConPTY terminals (`Textual` widgets in TUI, `xterm.js` in Web) with instant keyboard attach/detach.
- **Critique & Diff Feed:** Real-time `@mention` conversation threads alongside git diffs and human approval buttons.
- **Token & Quota Ledger:** Per-CLI cooldown status, turn/token budgets, and `ReToken` + `Caveman` savings metrics.
- **Memory & Skills Explorer:** FTS5 search over project logs, cross-project recall, and distilled skills.

---

## 5. SQLite Schema Overview (WAL + FTS5)

Core tables in `closecode.db`:
- `projects(id, name, root_path, is_git, goals_json, policy_path, created_at)`
- `agents(id, adapter_type, binary_path, role, status, cooldown_until, max_concurrency)`
- `tasks(id, project_id, title, description, topology, isolation_mode, worktree_path, branch_name, status, assigned_agent_id, critique_round, max_rounds, budget_turns, used_turns, created_at, updated_at)`
- `task_dependencies(task_id, depends_on_task_id)`
- `messages(id, project_id, task_id, from_agent, to_agent, kind, body, created_at)`
- `approvals(id, project_id, task_id, action_type, payload_json, status, decided_at)`
- `usage_ledger(id, project_id, task_id, agent_id, turns, duration_ms, est_input_tokens, est_output_tokens, saved_tokens, created_at)`
- `memory_entries(id, scope, project_id, kind, title, body_compressed, source_task_id, created_at)` + `memory_fts` (`FTS5` virtual table)
- `skills(id, slug, title, body_compressed, file_path, verified_count, updated_at)` + `skills_fts` (`FTS5` virtual table)
- `audit_logs(id, project_id, task_id, actor, event_type, detail_json, created_at)`

---

## 6. Phased Implementation Milestones

1. **Milestone 1 — Core Runtime, Adapters, Worktrees, Policy & Live UI:**
   - Python `uv` project scaffold, SQLite WAL schema, loopback-secured FastAPI server, `pywinpty` ConPTY runner, adapters for `claude`/`codex`/`agy`, Git worktree manager, `closecode.yaml` policy + approval gate, basic Textual TUI + React/`xterm.js` live terminal shell.
2. **Milestone 2 — Hybrid Workflow ERP, Critique Bus & Heartbeats:**
   - Kanban + dependency DAG scheduler, global multi-project concurrency manager, local MCP server, `@mention` critique loop (`Build -> Critique -> Fix`), Paperclip-style heartbeats, and UI Kanban/Diff/Critique views.
3. **Milestone 3 — Token & Quota ERP Ledger (`ReToken` + `Caveman`):**
   - Managed `ReToken` proxy integration (with graceful fallback), Python `Caveman` prompt/handoff/memory compressor, soft/hard budget enforcement, rate-limit detection + quota-aware fallback routing, and Ledger UI.
4. **Milestone 4 — Hermes 2-Tier Memory, Distilled Skills & Portfolio Rollups:**
   - FTS5 cross-session/cross-project memory search, automatic post-verification skill distiller, crash checkpoints, and full multi-project ERP portfolio dashboard.

---

## 7. Verification Strategy

- **Unit & Contract Tests (`pytest`):** SQLite WAL/FTS5 queries, DAG topological unlocking, `closecode.yaml` path/command rule evaluation, secret redaction, Caveman compression invariants (code/paths/errors preserved), and budget hard-stops.
- **Windows ConPTY & Worktree Integration Tests:** Scripted fake CLI executables simulating `claude`/`codex`/`agy` turns, rate-limit errors, hang timeouts, and concurrent Git worktree edits + merge conflict handling.
- **End-to-End Smoke Suite:** Two simultaneous mock projects running three mock agents in parallel, exchanging `@mention` critiques over MCP, hitting an `ask_human` approval gate, logging `ReToken`/budget metrics, and distilling a reusable FTS5 skill.
