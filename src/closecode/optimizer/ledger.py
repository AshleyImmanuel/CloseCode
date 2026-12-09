"""Token budget enforcement (80% warn / 100% hard-stop) and quota-aware CLI fallback routing."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Literal

from closecode.adapters import AdapterRegistry
from closecode.db import Database

BudgetState = Literal["ok", "warning", "exceeded"]
DEFAULT_FALLBACK_ORDER: tuple[str, ...] = ("claude", "codex", "agy")


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


@dataclass(slots=True)
class BudgetCheck:
    """Budget utilization state for a task."""

    task_id: str | None
    used_turns: int
    budget_turns: int
    ratio: float
    state: BudgetState
    approval_created_id: str | None = None


class QuotaRouter:
    """Routes tasks away from rate-limited CLIs onto healthy authenticated fallback CLIs."""

    def __init__(self, db: Database, registry: AdapterRegistry) -> None:
        self.db = db
        self.registry = registry

    def mark_cooldown(self, adapter_type: str, seconds: int = 300) -> dict[str, Any] | None:
        """Place adapter_type on cooldown for `seconds`."""
        until = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
        return self.db.set_agent_cooldown(adapter_type, until, status="rate_limited")

    def clear_cooldown(self, adapter_type: str) -> dict[str, Any] | None:
        """Clear cooldown for adapter_type."""
        return self.db.set_agent_cooldown(adapter_type, None, status="idle")

    def is_on_cooldown(self, adapter_type: str, now: datetime | None = None) -> tuple[bool, str | None]:
        """Return (True, cooldown_until) if adapter_type is currently cooling down."""
        agent = self.db.get_agent(adapter_type)
        if not agent or not agent.get("cooldown_until"):
            return False, None
        until = _parse_iso(agent["cooldown_until"])
        if until is None:
            return False, None
        ref = now or datetime.now(timezone.utc)
        if until > ref:
            return True, agent["cooldown_until"]
        self.clear_cooldown(adapter_type)
        return False, None

    def pick_adapter(
        self,
        preferred: str,
        fallback_order: list[str] | tuple[str, ...] = DEFAULT_FALLBACK_ORDER,
    ) -> tuple[str | None, str]:
        """Return (selected_adapter, reason), falling back if preferred is cooling down or missing."""
        detected = {d.name: d for d in self.registry.list_detected()}
        candidates = [preferred, *[a for a in fallback_order if a != preferred]]
        reasons: list[str] = []
        for cand in candidates:
            info = detected.get(cand)
            if info is None or not info.available:
                reasons.append(f"{cand}:missing")
                continue
            cooling, until = self.is_on_cooldown(cand)
            if cooling:
                reasons.append(f"{cand}:cooldown_until_{until}")
                continue
            reason = "preferred" if cand == preferred else f"fallback_from_{preferred}"
            return cand, reason
        return None, "; ".join(reasons) or "no_available_adapters"


class UsageLedgerService:
    """Records token usage, checks 80%/100% task budgets, and pauses runaway tasks."""

    def __init__(
        self,
        db: Database,
        event_sink: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.db = db
        self._event_sink = event_sink

    def _emit(self, event: dict[str, Any]) -> None:
        if self._event_sink is not None:
            self._event_sink(event)

    def record_turn_usage(
        self,
        project_id: str,
        agent_id: str,
        turns: int = 1,
        duration_ms: int = 0,
        est_input_tokens: int = 0,
        est_output_tokens: int = 0,
        saved_tokens: int = 0,
        task_id: str | None = None,
    ) -> tuple[dict[str, Any], BudgetCheck | None]:
        """Persist usage and evaluate task turn budget thresholds (80% warn, 100% hard stop)."""
        entry = self.db.record_usage(
            project_id=project_id,
            agent_id=agent_id,
            turns=turns,
            duration_ms=duration_ms,
            est_input_tokens=est_input_tokens,
            est_output_tokens=est_output_tokens,
            saved_tokens=saved_tokens,
            task_id=task_id,
        )
        budget_check: BudgetCheck | None = None
        if task_id:
            updated = self.db.increment_task_turns(task_id, turns=turns)
            if updated is not None:
                budget_check = self.evaluate_task_budget(updated)
        self._emit({"type": "usage_recorded", "entry": entry, "budget": asdict(budget_check) if budget_check else None})
        return entry, budget_check

    def evaluate_task_budget(self, task: dict[str, Any]) -> BudgetCheck:
        """Check 80% warning and 100% hard-stop thresholds on a task."""
        used = int(task["used_turns"])
        limit = max(1, int(task["budget_turns"]))
        ratio = used / limit

        if ratio >= 1.0:
            approval_id: str | None = None
            if task["status"] not in ("waiting_approval", "done"):
                self.db.update_task(task["id"], status="waiting_approval")
                appr = self.db.create_approval(
                    project_id=task["project_id"],
                    session_id=None,
                    action_type="budget_exceeded",
                    payload={
                        "task_id": task["id"],
                        "title": task["title"],
                        "used_turns": used,
                        "budget_turns": limit,
                    },
                )
                approval_id = appr["id"]
                self._emit({"type": "approval_created", "approval": appr})
                self._emit({"type": "task_updated", "task": self.db.get_task(task["id"])})
            self._emit({"type": "budget_exceeded", "task_id": task["id"], "used_turns": used, "budget_turns": limit})
            return BudgetCheck(task["id"], used, limit, ratio, "exceeded", approval_id)

        if ratio >= 0.8:
            self._emit({"type": "budget_warning", "task_id": task["id"], "used_turns": used, "budget_turns": limit})
            return BudgetCheck(task["id"], used, limit, ratio, "warning")

        return BudgetCheck(task["id"], used, limit, ratio, "ok")
