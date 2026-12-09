"""Base CLI adapter model, agent state enum, and output state classifier."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from enum import StrEnum


class AgentState(StrEnum):
    """Unified lifecycle states for any wrapped CLI agent."""

    IDLE = "idle"
    WORKING = "working"
    WAITING_APPROVAL = "waiting_approval"
    RATE_LIMITED = "rate_limited"
    ERRORED = "errored"
    STOPPED = "stopped"


DEFAULT_RATE_LIMIT_MARKERS: tuple[str, ...] = (
    "rate limit",
    "rate_limit",
    "too many requests",
    "quota exceeded",
    "usage limit reached",
    "http 429",
)

DEFAULT_APPROVAL_MARKERS: tuple[str, ...] = (
    "[y/n]",
    "(y/n)",
    "approve?",
    "allow this action",
    "press enter to confirm",
)


@dataclass(slots=True)
class AdapterSpec:
    """Declarative specification for a wrapped CLI coding tool."""

    name: str
    display_name: str
    binary: str
    interactive_args: list[str] = field(default_factory=list)
    env_overrides: dict[str, str] = field(default_factory=dict)
    rate_limit_markers: list[str] = field(default_factory=lambda: list(DEFAULT_RATE_LIMIT_MARKERS))
    approval_markers: list[str] = field(default_factory=lambda: list(DEFAULT_APPROVAL_MARKERS))


@dataclass(slots=True)
class DetectedAdapter:
    """Availability status of a configured CLI adapter on the host."""

    name: str
    display_name: str
    binary: str
    resolved_path: str | None
    available: bool


class BaseCliAdapter:
    """Wraps a CLI tool binary without storing or requiring external API keys."""

    def __init__(self, spec: AdapterSpec) -> None:
        self.spec = spec

    def detect(self) -> DetectedAdapter:
        """Locate the CLI executable on PATH."""
        resolved = shutil.which(self.spec.binary)
        return DetectedAdapter(
            name=self.spec.name,
            display_name=self.spec.display_name,
            binary=self.spec.binary,
            resolved_path=resolved,
            available=resolved is not None,
        )

    def build_argv(self, extra_args: list[str] | None = None) -> list[str]:
        """Build the full argv list to spawn the CLI inside ConPTY."""
        detected = self.detect()
        exe = detected.resolved_path or self.spec.binary
        argv = [exe, *self.spec.interactive_args]
        if extra_args:
            argv.extend(extra_args)
        return argv

    def classify_output(self, text: str) -> AgentState | None:
        """Infer state transitions from CLI terminal output chunks."""
        lower = text.lower()
        for marker in self.spec.rate_limit_markers:
            if marker.lower() in lower:
                return AgentState.RATE_LIMITED
        for marker in self.spec.approval_markers:
            if marker.lower() in lower:
                return AgentState.WAITING_APPROVAL
        return None
