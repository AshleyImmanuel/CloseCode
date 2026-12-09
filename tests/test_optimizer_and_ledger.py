"""Tests for Caveman compression, ReToken fallback compaction, budget hard-stops, and QuotaRouter."""

import sys
from pathlib import Path

from closecode.adapters import AdapterRegistry, AdapterSpec
from closecode.db import Database
from closecode.optimizer import (
    QuotaRouter,
    ReTokenManager,
    UsageLedgerService,
    caveman_compress,
    compact_command_output,
)


def test_caveman_compress_preserves_code_paths_and_negations() -> None:
    sample = (
        "Please make sure to check the database file at `src/closecode/db.py` before you should edit it.\n"
        "In order to prevent leaks, never disable the token check.\n"
        "```python\n"
        "def keep_exact():\n"
        "    return 'the exact string in code'\n"
        "```\n"
        "AssertionError: expected 200 not 403\n"
    )
    res = caveman_compress(sample)
    assert res.compressed_chars < res.original_chars
    assert res.saved_tokens >= 1
    assert "`src/closecode/db.py`" in res.compressed
    assert "return 'the exact string in code'" in res.compressed
    assert "never" in res.compressed
    assert "AssertionError: expected 200 not 403" in res.compressed


def test_compact_command_output_dedups_and_retoken_status() -> None:
    raw = "\n".join(
        [
            "\x1b[32m.\x1b[0m",
            "passed",
            "warning: unused var",
            "warning: unused var",
            "warning: unused var",
            "FAILED tests/test_api.py::test_auth - AssertionError",
        ]
    )
    compacted, saved = compact_command_output(raw)
    assert "\x1b" not in compacted
    assert "(repeated x3)" in compacted
    assert "FAILED tests/test_api.py::test_auth" in compacted
    assert saved >= 1

    mgr = ReTokenManager()
    st = mgr.status()
    assert st.mode in ("retoken_proxy", "retoken_ready", "builtin_compactor")


def test_budget_80_warn_and_100_hard_stop(tmp_path: Path) -> None:
    db = Database(tmp_path / "closecode.db")
    events: list[dict] = []
    ledger = UsageLedgerService(db=db, event_sink=events.append)
    try:
        proj = db.add_project("p", tmp_path / "p", is_git=False)
        task = db.create_task(proj["id"], "Run checks", budget_turns=5)

        _, check1 = ledger.record_turn_usage(proj["id"], "claude", turns=4, est_input_tokens=400, saved_tokens=120, task_id=task["id"])
        assert check1 is not None
        assert check1.state == "warning"
        assert any(e["type"] == "budget_warning" for e in events)

        _, check2 = ledger.record_turn_usage(proj["id"], "claude", turns=1, est_input_tokens=100, saved_tokens=30, task_id=task["id"])
        assert check2 is not None
        assert check2.state == "exceeded"
        assert check2.approval_created_id is not None

        paused = db.get_task(task["id"])
        assert paused is not None
        assert paused["status"] == "waiting_approval"

        summary = db.summarize_usage(project_id=proj["id"])
        assert summary["totals"]["turns"] == 5
        assert summary["totals"]["saved_tokens"] == 150
    finally:
        db.close()


def test_quota_router_falls_back_when_preferred_is_on_cooldown(tmp_path: Path) -> None:
    db = Database(tmp_path / "closecode.db")
    reg = AdapterRegistry()
    reg.register(AdapterSpec(name="claude", display_name="Claude", binary=sys.executable))
    reg.register(AdapterSpec(name="codex", display_name="Codex", binary=sys.executable))
    router = QuotaRouter(db=db, registry=reg)
    try:
        sel1, reason1 = router.pick_adapter("claude", fallback_order=("claude", "codex"))
        assert sel1 == "claude"
        assert reason1 == "preferred"

        router.mark_cooldown("claude", seconds=120)
        sel2, reason2 = router.pick_adapter("claude", fallback_order=("claude", "codex"))
        assert sel2 == "codex"
        assert "fallback_from_claude" in reason2

        router.clear_cooldown("claude")
        sel3, reason3 = router.pick_adapter("claude", fallback_order=("claude", "codex"))
        assert sel3 == "claude"
        assert reason3 == "preferred"
    finally:
        db.close()
