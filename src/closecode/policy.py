"""NemoClaw-inspired declarative governance policy (closecode.yaml)."""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

DecisionKind = Literal["allow", "ask_human", "deny"]

DEFAULT_DENY_PATHS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.pfx",
    "*.p12",
    ".ssh/*",
    "secrets/*",
)

DEFAULT_ALLOW_COMMANDS: tuple[str, ...] = (
    "pytest",
    "uv run",
    "python -m pytest",
    "git status",
    "git diff",
    "git log",
    "git add",
    "git commit",
)

DEFAULT_ASK_COMMANDS: tuple[str, ...] = (
    "git push",
    "git merge",
    "git rebase",
    "git reset --hard",
    "rm ",
    "del ",
    "remove-item",
    "pip install",
    "uv add",
    "npm install",
    "pnpm add",
)

DEFAULT_DENY_COMMANDS: tuple[str, ...] = (
    "rm -rf /",
    "format ",
    "shutdown ",
    "reg delete",
)

DEFAULT_ESSENTIAL_ENV: tuple[str, ...] = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "HOME",
    "LOCALAPPDATA",
    "APPDATA",
    "PROGRAMDATA",
    "TERM",
    "COLORTERM",
    "WT_SESSION",
)

_SENSITIVE_ENV_SUFFIXES: tuple[str, ...] = (
    "_SECRET",
    "_API_KEY",
    "_PRIVATE_KEY",
    "_PASSWORD",
    "_ACCESS_KEY",
)


@dataclass(slots=True)
class PolicyDecision:
    """Result of evaluating a path or command against closecode.yaml."""

    decision: DecisionKind
    reason: str


@dataclass(slots=True)
class GovernancePolicy:
    """Loaded closecode.yaml security policy for a project."""

    project_root: Path
    allow_paths: list[str] = field(default_factory=lambda: ["."])
    deny_paths: list[str] = field(default_factory=lambda: list(DEFAULT_DENY_PATHS))
    allow_commands: list[str] = field(default_factory=lambda: list(DEFAULT_ALLOW_COMMANDS))
    ask_commands: list[str] = field(default_factory=lambda: list(DEFAULT_ASK_COMMANDS))
    deny_commands: list[str] = field(default_factory=lambda: list(DEFAULT_DENY_COMMANDS))
    default_command_decision: DecisionKind = "ask_human"
    strip_env_prefixes: list[str] = field(default_factory=lambda: ["AWS_SECRET", "STRIPE_", "DATABASE_URL"])
    keep_env_vars: list[str] = field(default_factory=lambda: list(DEFAULT_ESSENTIAL_ENV))

    @classmethod
    def load(cls, project_root: Path, policy_file: Path | None = None) -> "GovernancePolicy":
        """Load closecode.yaml from project_root or return safe defaults."""
        root = Path(project_root).resolve()
        candidate = Path(policy_file).resolve() if policy_file else (root / "closecode.yaml")
        policy = cls(project_root=root)
        if not candidate.exists():
            return policy
        raw: dict[str, Any] = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
        paths_cfg = raw.get("paths") or {}
        cmds_cfg = raw.get("commands") or {}
        env_cfg = raw.get("env_isolation") or {}

        if "allow" in paths_cfg:
            policy.allow_paths = list(paths_cfg["allow"])
        if "deny" in paths_cfg:
            policy.deny_paths = list(paths_cfg["deny"])
        if "allow" in cmds_cfg:
            policy.allow_commands = list(cmds_cfg["allow"])
        if "ask_human" in cmds_cfg:
            policy.ask_commands = list(cmds_cfg["ask_human"])
        if "deny" in cmds_cfg:
            policy.deny_commands = list(cmds_cfg["deny"])
        if "default_unknown" in cmds_cfg and cmds_cfg["default_unknown"] in ("allow", "ask_human", "deny"):
            policy.default_command_decision = cmds_cfg["default_unknown"]
        if "strip_prefixes" in env_cfg:
            policy.strip_env_prefixes = list(env_cfg["strip_prefixes"])
        if "keep_vars" in env_cfg:
            policy.keep_env_vars = list(env_cfg["keep_vars"])
        return policy

    def check_path(self, target_path: str | Path, extra_roots: list[Path] | None = None) -> PolicyDecision:
        """Verify target_path stays within allowed roots and does not match deny patterns."""
        raw_path = Path(target_path)
        resolved = raw_path.resolve() if raw_path.is_absolute() else (self.project_root / raw_path).resolve()

        allowed_roots = [(self.project_root / p).resolve() for p in self.allow_paths]
        if extra_roots:
            allowed_roots.extend(Path(r).resolve() for r in extra_roots)

        matched_root: Path | None = None
        for root in allowed_roots:
            if resolved == root or root in resolved.parents:
                matched_root = root
                break
        if matched_root is None:
            return PolicyDecision("deny", f"Path escapes allowed workspace: {resolved}")

        rel_posix = resolved.relative_to(matched_root).as_posix()
        name = resolved.name
        for pattern in self.deny_paths:
            if fnmatch.fnmatch(rel_posix, pattern) or fnmatch.fnmatch(name, pattern):
                return PolicyDecision("deny", f"Path matches blocked pattern '{pattern}': {rel_posix}")
        return PolicyDecision("allow", "Path within workspace allowlist")

    def classify_command(self, command: str) -> PolicyDecision:
        """Classify a shell/tool command as allow, ask_human, or deny."""
        normalized = " ".join(command.strip().lower().split())
        if not normalized:
            return PolicyDecision("deny", "Empty command")
        for pat in self.deny_commands:
            if pat.lower() in normalized:
                return PolicyDecision("deny", f"Matches denied command rule '{pat}'")
        for pat in self.ask_commands:
            if pat.lower() in normalized:
                return PolicyDecision("ask_human", f"Requires human approval ('{pat}')")
        for pat in self.allow_commands:
            if normalized.startswith(pat.lower()):
                return PolicyDecision("allow", f"Matches allowed command prefix '{pat}'")
        return PolicyDecision(self.default_command_decision, "Default policy for unclassified command")

    def scrub_env(self, base_env: dict[str, str] | None = None, extra_env: dict[str, str] | None = None) -> dict[str, str]:
        """Return an environment preserving OS/CLI-auth essentials while stripping sensitive vars."""
        source = dict(os.environ if base_env is None else base_env)
        keep_upper = {v.upper() for v in self.keep_env_vars}
        strip_upper = tuple(p.upper() for p in self.strip_env_prefixes)

        cleaned: dict[str, str] = {}
        for key, val in source.items():
            upper = key.upper()
            if upper in keep_upper or upper.startswith("CLOSECODE_"):
                cleaned[key] = val
                continue
            if upper.startswith(strip_upper) or upper.endswith(_SENSITIVE_ENV_SUFFIXES):
                continue
            cleaned[key] = val

        if extra_env:
            cleaned.update(extra_env)
        return cleaned
