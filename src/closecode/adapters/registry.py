"""Built-in and custom YAML-defined CLI adapter registry."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from closecode.adapters.base import AdapterSpec, BaseCliAdapter, DetectedAdapter

BUILTIN_SPECS: tuple[AdapterSpec, ...] = (
    AdapterSpec(
        name="claude",
        display_name="Claude Code CLI",
        binary="claude",
    ),
    AdapterSpec(
        name="codex",
        display_name="OpenAI Codex CLI",
        binary="codex",
    ),
    AdapterSpec(
        name="agy",
        display_name="Antigravity CLI",
        binary="agy",
    ),
    AdapterSpec(
        name="pwsh",
        display_name="PowerShell",
        binary="pwsh",
        interactive_args=["-NoLogo"],
    ),
)


class AdapterRegistry:
    """Registry of built-in and user-configured CLI adapters."""

    def __init__(self, custom_file: Path | None = None) -> None:
        self._adapters: dict[str, BaseCliAdapter] = {
            spec.name: BaseCliAdapter(spec) for spec in BUILTIN_SPECS
        }
        if custom_file and custom_file.exists():
            self._load_yaml(custom_file)

    def _load_yaml(self, path: Path) -> None:
        raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for entry in raw.get("adapters", []):
            name = str(entry["name"]).strip()
            spec = AdapterSpec(
                name=name,
                display_name=str(entry.get("display_name", name)),
                binary=str(entry["binary"]),
                interactive_args=[str(a) for a in entry.get("interactive_args", [])],
                env_overrides={str(k): str(v) for k, v in (entry.get("env") or {}).items()},
            )
            self._adapters[name] = BaseCliAdapter(spec)

    def get(self, name: str) -> BaseCliAdapter:
        """Return adapter by name or raise KeyError."""
        if name not in self._adapters:
            raise KeyError(f"Unknown CLI adapter: {name}")
        return self._adapters[name]

    def register(self, spec: AdapterSpec) -> BaseCliAdapter:
        """Register or override an adapter dynamically."""
        adapter = BaseCliAdapter(spec)
        self._adapters[spec.name] = adapter
        return adapter

    def list_detected(self) -> list[DetectedAdapter]:
        """Detect availability of all registered CLI adapters."""
        return [adapter.detect() for adapter in self._adapters.values()]
