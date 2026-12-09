"""Managed AshleyImmanuel/ReToken proxy integration with zero-dependency local log compaction fallback."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass

from closecode.optimizer.caveman import estimate_tokens

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PASSING_NOISE_RE = re.compile(r"^\s*(?:\.|ok\b|passed\b|compiling\b|downloading\b|fetching\b)", re.IGNORECASE)


@dataclass(slots=True)
class ReTokenStatus:
    """Availability and runtime state of the local ReToken Rust proxy."""

    installed: bool
    binary_path: str | None
    running: bool
    proxy_port: int | None
    mode: str


class ReTokenManager:
    """Detects and optionally supervises a local ReToken proxy on 127.0.0.1."""

    def __init__(self, proxy_port: int = 8787) -> None:
        self.proxy_port = proxy_port
        self._proc: subprocess.Popen[str] | None = None

    def detect_binary(self) -> str | None:
        """Locate retoken executable via CLOSECODE_RETOKEN_BIN or PATH."""
        override = os.environ.get("CLOSECODE_RETOKEN_BIN")
        if override and shutil.which(override):
            return shutil.which(override)
        return shutil.which("retoken")

    def status(self) -> ReTokenStatus:
        """Report ReToken binary availability and fallback mode."""
        binary = self.detect_binary()
        running = self._proc is not None and self._proc.poll() is None
        return ReTokenStatus(
            installed=binary is not None,
            binary_path=binary,
            running=running,
            proxy_port=self.proxy_port if running else None,
            mode="retoken_proxy" if running else ("retoken_ready" if binary else "builtin_compactor"),
        )

    def stop(self) -> None:
        """Stop managed ReToken subprocess if started by CloseCode."""
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None


def compact_command_output(raw_output: str, max_lines: int = 60) -> tuple[str, int]:
    """Deduplicate repeated lines and strip ANSI/passing boilerplate while keeping errors and paths."""
    if not raw_output:
        return "", 0
    cleaned = _ANSI_RE.sub("", raw_output)
    lines = [line.rstrip() for line in cleaned.splitlines() if line.strip()]
    if not lines:
        return "", estimate_tokens(raw_output)

    deduped: list[str] = []
    prev: str | None = None
    repeat_count = 0
    noise_collapsed = 0

    for line in lines:
        is_important = any(
            kw in line.lower()
            for kw in ("error", "fail", "exception", "traceback", "warn", "assert", "line ", ":\\", "/")
        )
        if not is_important and _PASSING_NOISE_RE.match(line):
            noise_collapsed += 1
            continue
        if line == prev:
            repeat_count += 1
            continue
        if repeat_count > 0 and deduped:
            deduped[-1] = f"{deduped[-1]} (repeated x{repeat_count + 1})"
            repeat_count = 0
        deduped.append(line)
        prev = line

    if repeat_count > 0 and deduped:
        deduped[-1] = f"{deduped[-1]} (repeated x{repeat_count + 1})"

    if noise_collapsed > 0:
        deduped.insert(0, f"[omitted {noise_collapsed} passing/progress lines]")

    if len(deduped) > max_lines:
        head = deduped[: max_lines // 3]
        tail = deduped[-(max_lines - len(head)) :]
        omitted = len(deduped) - len(head) - len(tail)
        deduped = [*head, f"... [{omitted} lines omitted; recover via ReToken/diff] ...", *tail]

    compacted = "\n".join(deduped)
    saved = max(0, estimate_tokens(raw_output) - estimate_tokens(compacted))
    return compacted, saved
