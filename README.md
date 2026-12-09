# CloseCode

Local-first, zero-telemetry open-source Agentic Workflow ERP for orchestrating CLI AI coding agents (`claude`, `codex`, `agy`, and custom CLIs) across single or multiple projects using native local logins without API keys.

## Architecture & Docs

- [Architecture Spec](docs/superpowers/specs/2026-12-09-closecode-erp-design.md)
- [Milestone 1 Plan](docs/superpowers/plans/2026-12-09-milestone-1-core-runtime.md)

## Implemented Capabilities (Milestones 1–4)

- **Privacy & Security**: Loopback-only (`127.0.0.1`), `Host`/`Origin` DNS-rebinding & CSRF checks, session bearer auth, secret redaction, NemoClaw-style `closecode.yaml` path/command/env guardrails, human approval gates, and single-file SQLite (WAL + FTS5).
- **Multi-Project & Parallel Isolation**: Run `claude`, `codex`, `agy`, and custom `adapters.yaml` CLIs simultaneously across one or multiple projects via Git worktrees or shared advisory-lock mode over Windows ConPTY (`pywinpty`).
- **Hybrid Collaboration & MCP**: Kanban + cycle-checked dependency DAGs, peer `@mention` critique loops with round-cap escalation, Paperclip-style heartbeats, and local stdio MCP server (`python -m closecode.mcp_server`).
- **Token & Quota Optimizer**: `Caveman` prompt/memory compression, managed `ReToken` (`AshleyImmanuel/ReToken`) proxy detection + built-in log-compaction fallback, 80%/100% task budget hard-stops, and rate-limit cooldown fallback routing.
- **Hermes 2-Tier Memory & Skills**: SQLite+FTS5 project/global recall, post-task skill distillation (`.md` + `skills_fts`), crash checkpoints, and portfolio rollups.
- **Dual Cockpit**: Synced Textual TUI (`closecode tui`) and React + `xterm.js` Web ERP (`closecode web`).

## Quick Start (Windows)

```powershell
# 1. Install Python dependencies
uv sync

# 2. Build the local Web ERP UI bundle
npm --prefix web install
npm --prefix web run build

# 3. Register local project(s)
uv run closecode project add C:\path\to\project-a
uv run closecode project add C:\path\to\project-b

# 4. Launch TUI and/or Web ERP (both attach to the same 127.0.0.1 server)
uv run closecode tui
uv run closecode web

# 5. Optional: attach CloseCode's local stdio MCP server to any CLI
uv run python -m closecode.mcp_server

# 6. Stop local server
uv run closecode stop
```

## Tests

```powershell
uv run pytest -v
```
