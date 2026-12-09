"""Tests for Git worktree isolation, diff extraction, cleanup, and advisory locks."""

import subprocess
from pathlib import Path

from closecode.worktree import (
    SharedLockRegistry,
    create_worktree,
    get_workspace_diff,
    is_git_repo,
    remove_worktree,
)


def _init_temp_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo_dir, check=True, capture_output=True)
    (repo_dir / "app.py").write_text("print('v1')\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo_dir, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo_dir, check=True, capture_output=True)


def test_parallel_worktrees_isolate_edits_and_extract_diff(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_temp_repo(repo)
    assert is_git_repo(repo)

    wt_a = create_worktree(repo, "sess_a")
    wt_b = create_worktree(repo, "sess_b")
    assert wt_a.worktree_path.exists()
    assert wt_b.worktree_path.exists()

    (wt_a.worktree_path / "app.py").write_text("print('agent_a')\n", encoding="utf-8")
    (wt_b.worktree_path / "app.py").write_text("print('agent_b')\n", encoding="utf-8")

    # Main repo remains untouched while both agents work concurrently
    assert (repo / "app.py").read_text(encoding="utf-8") == "print('v1')\n"

    diff_a = get_workspace_diff(wt_a.worktree_path)
    assert "app.py" in diff_a["status"]
    assert "agent_a" in diff_a["diff"]

    remove_worktree(repo, wt_a.worktree_path, wt_a.branch_name, force=True)
    remove_worktree(repo, wt_b.worktree_path, wt_b.branch_name, force=True)
    assert not wt_a.worktree_path.exists()


def test_shared_lock_registry_prevents_concurrent_write_collision(tmp_path: Path) -> None:
    locks = SharedLockRegistry()
    target = tmp_path / "main.py"
    assert locks.acquire(target, "sess_1") is True
    assert locks.acquire(target, "sess_2") is False
    assert locks.release_session("sess_1") == 1
    assert locks.acquire(target, "sess_2") is True
