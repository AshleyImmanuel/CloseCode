# CloseCode

Local-first, zero-telemetry open-source Agentic Workflow ERP for orchestrating CLI AI coding agents (`claude`, `codex`, `agy`, and custom CLIs) using native local logins without API keys.

## Docs

- [Architecture Spec](docs/superpowers/specs/2026-12-09-closecode-erp-design.md)
- [Milestone 1 Plan](docs/superpowers/plans/2026-12-09-milestone-1-core-runtime.md)

## Quick Start (Windows, Milestone 1)

```powershell
# 1. Install Python dependencies
uv sync

# 2. Build the local Web ERP UI bundle
npm --prefix web install
npm --prefix web run build

# 3. Register a local project
uv run closecode project add C:\path\to\your\project

# 4. Launch TUI and/or Web ERP (both connect to the same local 127.0.0.1 server)
uv run closecode tui
uv run closecode web

# 5. Stop the local server when done
uv run closecode stop
```

## Tests

```powershell
uv run pytest -v
```
