"""Git worktree manager and shared-workspace advisory lock registry."""

from __future__ import annotations

import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path


class WorktreeError(RuntimeError):
    """Raised when a Git worktree operation fails."""


def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def is_git_repo(path: str | Path) -> bool:
    """Return True if path resides inside a Git work tree."""
    root = Path(path).resolve()
    if not root.exists():
        return False
    res = _run_git(root, "rev-parse", "--is-inside-work-tree")
    return res.returncode == 0 and res.stdout.strip().lower() == "true"


def has_head_commit(repo_root: Path) -> bool:
    """Return True if the repository already has at least one commit."""
    res = _run_git(repo_root, "rev-parse", "--verify", "HEAD")
    return res.returncode == 0


@dataclass(slots=True)
class WorktreeHandle:
    """Descriptor for an isolated agent worktree."""

    session_id: str
    repo_root: Path
    worktree_path: Path
    branch_name: str


def create_worktree(repo_root: str | Path, session_id: str, base_ref: str = "HEAD") -> WorktreeHandle:
    """Create a dedicated Git worktree and branch for an agent session."""
    root = Path(repo_root).resolve()
    if not is_git_repo(root):
        raise WorktreeError(f"Not a Git repository: {root}")
    if not has_head_commit(root):
        raise WorktreeError("Repository has no commits yet; make an initial commit or use shared mode.")

    wt_dir = root / ".closecode" / "worktrees" / session_id
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    branch_name = f"closecode/{session_id}"

    res = _run_git(root, "worktree", "add", "-b", branch_name, str(wt_dir), base_ref)
    if res.returncode != 0:
        raise WorktreeError(res.stderr.strip() or res.stdout.strip() or "git worktree add failed")
    return WorktreeHandle(session_id=session_id, repo_root=root, worktree_path=wt_dir, branch_name=branch_name)


def get_workspace_diff(workdir: str | Path) -> dict[str, str]:
    """Return git status --short and unified diff for a workspace or worktree."""
    root = Path(workdir).resolve()
    if not is_git_repo(root):
        return {"status": "", "diff": ""}
    status_res = _run_git(root, "status", "--short")
    diff_res = _run_git(root, "diff", "HEAD")
    return {
        "status": status_res.stdout.strip(),
        "diff": diff_res.stdout,
    }


def remove_worktree(
    repo_root: str | Path,
    worktree_path: str | Path,
    branch_name: str | None = None,
    force: bool = True,
) -> None:
    """Remove a worktree and optionally delete its temporary session branch."""
    root = Path(repo_root).resolve()
    wt = Path(worktree_path).resolve()
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(str(wt))
    res = _run_git(root, *args)
    if res.returncode != 0 and wt.exists():
        raise WorktreeError(res.stderr.strip() or "git worktree remove failed")
    _run_git(root, "worktree", "prune")
    if branch_name:
        _run_git(root, "branch", "-D" if force else "-d", branch_name)


class SharedLockRegistry:
    """Advisory per-file lock registry for shared-directory mode."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._owners: dict[Path, str] = {}

    def acquire(self, path: str | Path, session_id: str) -> bool:
        """Acquire advisory lock on path for session_id; returns False if held by another session."""
        resolved = Path(path).resolve()
        with self._lock:
            owner = self._owners.get(resolved)
            if owner is None or owner == session_id:
                self._owners[resolved] = session_id
                return True
            return False

    def release_session(self, session_id: str) -> int:
        """Release all advisory locks held by session_id."""
        with self._lock:
            to_delete = [p for p, owner in self._owners.items() if owner == session_id]
            for p in to_delete:
                del self._owners[p]
            return len(to_delete)
