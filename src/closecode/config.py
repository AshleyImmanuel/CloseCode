"""Runtime configuration, loopback security helpers, and secret redaction."""

from __future__ import annotations

import json
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

LOOPBACK_HOST = "127.0.0.1"
DEFAULT_PORT = 7432

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(sk-[A-Za-z0-9_-]{12,})"),
    re.compile(r"(gh[pousr]_[A-Za-z0-9]{16,})"),
    re.compile(r"(AIza[0-9A-Za-z_-]{20,})"),
    re.compile(r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"]?([A-Za-z0-9._\-/+]{8,})['\"]?"),
    re.compile(r"(?i)(Bearer\s+)([A-Za-z0-9._\-/+]{12,})"),
)


def default_data_dir() -> Path:
    """Return the local user data directory for CloseCode state."""
    override = os.environ.get("CLOSECODE_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "CloseCode"
    return Path.home() / ".closecode"


def redact_secrets(text: str) -> str:
    """Mask common API keys, bearer tokens, and secret assignments before persistence."""
    if not text:
        return text
    masked = text
    for pattern in _SECRET_PATTERNS:
        if pattern.groups >= 2:
            masked = pattern.sub(lambda m: f"{m.group(1)}=[REDACTED]" if "=" in m.group(0) or ":" in m.group(0) else f"{m.group(1)}[REDACTED]", masked)
        else:
            masked = pattern.sub("[REDACTED]", masked)
    return masked


@dataclass(slots=True)
class RuntimeConfig:
    """Configuration for the local-only CloseCode control plane."""

    data_dir: Path
    db_path: Path
    runtime_file: Path
    host: str = LOOPBACK_HOST
    port: int = DEFAULT_PORT
    bearer_token: str = ""

    @classmethod
    def load(cls, data_dir: Path | None = None, port: int = DEFAULT_PORT) -> "RuntimeConfig":
        """Build a RuntimeConfig rooted in data_dir and generate a fresh session token."""
        root = (data_dir or default_data_dir()).resolve()
        root.mkdir(parents=True, exist_ok=True)
        return cls(
            data_dir=root,
            db_path=root / "closecode.db",
            runtime_file=root / "runtime.json",
            host=LOOPBACK_HOST,
            port=port,
            bearer_token=secrets.token_urlsafe(32),
        )

    def write_runtime_info(self, pid: int, actual_port: int) -> None:
        """Persist active server coordinates locally for CLI/TUI auto-discovery."""
        payload = {
            "host": self.host,
            "port": actual_port,
            "pid": pid,
            "token": self.bearer_token,
        }
        self.runtime_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def clear_runtime_info(self) -> None:
        """Remove runtime discovery file on clean server shutdown."""
        if self.runtime_file.exists():
            self.runtime_file.unlink()

    @staticmethod
    def read_runtime_info(data_dir: Path | None = None) -> dict[str, object] | None:
        """Read active server connection metadata if present."""
        root = (data_dir or default_data_dir()).resolve()
        runtime_file = root / "runtime.json"
        if not runtime_file.exists():
            return None
        try:
            data = json.loads(runtime_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None
