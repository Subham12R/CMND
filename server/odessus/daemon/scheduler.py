"""Admission for queued turns: which ``provider.turn.start`` may run next.

Queued turns are considered oldest first (outbox order). The first one whose
limits all have room is admitted, so a turn blocked by its own target or plan
never holds up turns that could run elsewhere, while turns that share a
target or plan still start in order. The limits:

- ``global_limit``: turns running at once across everything;
- ``target_limits``: per execution target (``trusted_host`` defaults lower
  because nothing contains it);
- ``plan_limit``: per plan. Runs of one plan share its worktree, and
  parallel steps are off in v1 (decision D8), so this defaults to 1.

Memory pressure gates admission on top: at ``warn`` the global limit is
halved, and at ``critical`` nothing new starts. Turns already running are
never stopped by the scheduler. A turn whose target has no runner is
admitted at once, so it fails fast instead of waiting for a slot.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import sys
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping

from odessus.daemon.store import ControlStore


TURN_START = "provider.turn.start"
PRESSURE_LEVELS = ("normal", "warn", "critical")


@dataclass(frozen=True, slots=True)
class SchedulerLimits:
    global_limit: int = 3
    target_limits: Mapping[str, int] = field(
        default_factory=lambda: {"seatbelt": 3, "seatbelt_strict": 3, "trusted_host": 2}
    )
    plan_limit: int = 1

    def __post_init__(self) -> None:
        if self.global_limit <= 0 or self.plan_limit <= 0:
            raise ValueError("limits must be positive")
        if any(limit <= 0 for limit in self.target_limits.values()):
            raise ValueError("target limits must be positive")

    def as_dict(self) -> dict[str, object]:
        return {"global": self.global_limit, "targets": dict(self.target_limits), "plan": self.plan_limit}


@dataclass(frozen=True, slots=True)
class ActiveTurn:
    run_id: str
    target: str
    plan_id: str | None


@dataclass(frozen=True, slots=True)
class QueuedTurn:
    effect_id: str
    run_id: str
    target: str
    plan_id: str | None
    waiting_on: str | None  # None: admissible now

    def as_dict(self) -> dict[str, object]:
        return {
            "run_id": self.run_id,
            "target": self.target,
            "plan_id": self.plan_id,
            "waiting_on": self.waiting_on,
        }


PressureProbe = Callable[[], str]  # normal | warn | critical


def no_pressure() -> str:
    return "normal"


def system_memory_pressure() -> str:
    """macOS memory pressure from ``kern.memorystatus_vm_pressure_level`` (1, 2, 4)."""
    if sys.platform != "darwin":
        return "normal"
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        value = ctypes.c_int(0)
        size = ctypes.c_size_t(ctypes.sizeof(value))
        if libc.sysctlbyname(b"kern.memorystatus_vm_pressure_level", ctypes.byref(value), ctypes.byref(size), None, 0):
            return "normal"
    except (OSError, AttributeError):
        return "normal"  # unknown pressure never blocks work on its own
    return {2: "warn", 4: "critical"}.get(value.value, "normal")


class Scheduler:
    def __init__(
        self,
        store: ControlStore,
        limits: SchedulerLimits | None = None,
        *,
        pressure: PressureProbe = no_pressure,
    ) -> None:
        self._store = store
        self.limits = limits or SchedulerLimits()
        self._pressure = pressure

    def plan_of(self, payload: Mapping[str, object]) -> str | None:
        thread = self._store.projection("thread", str(payload.get("thread_id")))
        return str(thread["plan_id"]) if thread and thread.get("plan_id") else None

    def queue(self, active: Iterable[ActiveTurn], runnable_targets: Iterable[str]) -> list[QueuedTurn]:
        """Every queued turn in order, each with what it is waiting on (if anything).

        Turns marked admissible are counted as if started, so the list shows
        what would happen if the worker admitted them one after another.
        """
        active = list(active)
        runnable = set(runnable_targets)
        pressure = self._pressure()
        global_limit = self.limits.global_limit
        if pressure == "warn":
            global_limit = max(1, global_limit // 2)
        running = len(active)
        by_target: dict[str, int] = {}
        by_plan: dict[str, int] = {}
        for turn in active:
            by_target[turn.target] = by_target.get(turn.target, 0) + 1
            if turn.plan_id:
                by_plan[turn.plan_id] = by_plan.get(turn.plan_id, 0) + 1

        queued: list[QueuedTurn] = []
        for effect in self._store.effects("pending"):
            if effect.kind != TURN_START:
                continue
            target = str(effect.payload.get("execution_target"))
            plan_id = self.plan_of(effect.payload)
            reason = None
            if target in runnable:
                target_limit = self.limits.target_limits.get(target, global_limit)
                if pressure == "critical":
                    reason = "memory pressure is critical"
                elif running >= global_limit:
                    reason = f"global limit of {global_limit} running turns"
                elif by_target.get(target, 0) >= target_limit:
                    reason = f"{target} limit of {target_limit} running turns"
                elif plan_id and by_plan.get(plan_id, 0) >= self.limits.plan_limit:
                    reason = "another run of this plan is active"
                if reason is None:
                    running += 1
                    by_target[target] = by_target.get(target, 0) + 1
                    if plan_id:
                        by_plan[plan_id] = by_plan.get(plan_id, 0) + 1
            queued.append(QueuedTurn(effect.effect_id, str(effect.payload.get("run_id")), target, plan_id, reason))
        return queued

    def next(self, active: Iterable[ActiveTurn], runnable_targets: Iterable[str]) -> QueuedTurn | None:
        for turn in self.queue(active, runnable_targets):
            if turn.waiting_on is None:
                return turn
        return None

    def state(self, active: Iterable[ActiveTurn], runnable_targets: Iterable[str]) -> dict[str, object]:
        active = list(active)
        return {
            "limits": self.limits.as_dict(),
            "pressure": self._pressure(),
            "active": [{"run_id": t.run_id, "target": t.target, "plan_id": t.plan_id} for t in active],
            "queued": [turn.as_dict() for turn in self.queue(active, runnable_targets)],
        }
