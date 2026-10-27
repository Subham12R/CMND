"""Startup recovery after a crash or ``kill -9``.

Turn processes run in their own process groups, so they can outlive the
daemon, but their output pipes and supervision died with it. Before new work
is admitted, every run that was in flight is ended:

- an in-flight ``provider.turn.start`` effect is retired, and if its recorded
  process is still the same process (pid and start time both match, so a
  reused PID is never touched) its process group is terminated;
- the run is recorded as ``interrupted`` with the reason "daemon restarted";
- runs left ``starting``/``running`` without an in-flight effect are ended
  the same way.

Effects that were still ``pending`` never started and run normally.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from dataclasses import dataclass, field
from typing import Mapping, Protocol

from odessus.daemon.bus import CommandBus, effect_result_command_id, utc_now
from odessus.daemon.store import ControlStore


RESTART_REASON = "daemon restarted"


class ProcessInspector(Protocol):
    def is_same_process(self, pid: int, started_at: str) -> bool: ...

    def terminate_group(self, pgid: int) -> None: ...


class SystemProcessInspector:
    def __init__(self, *, grace_seconds: float = 1.0) -> None:
        self._grace = grace_seconds

    @staticmethod
    def start_time(pid: int) -> str | None:
        completed = subprocess.run(
            ["/bin/ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True
        )
        value = completed.stdout.strip()
        return value or None

    def is_same_process(self, pid: int, started_at: str) -> bool:
        return bool(started_at) and self.start_time(pid) == started_at

    def terminate_group(self, pgid: int) -> None:
        # EPERM means the group isn't ours, or only unreaped zombies remain
        # (macOS); either way there is nothing left that we may signal.
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            return
        deadline = time.monotonic() + self._grace
        while time.monotonic() < deadline:
            try:
                os.killpg(pgid, 0)
            except (ProcessLookupError, PermissionError):
                return
            time.sleep(0.05)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


@dataclass(slots=True)
class RecoveryReport:
    interrupted_runs: list[str] = field(default_factory=list)
    terminated_groups: list[int] = field(default_factory=list)
    retired_effects: list[str] = field(default_factory=list)


def _started_process(store: ControlStore, run_id: str) -> Mapping[str, object] | None:
    process = None
    for event in store.events_after(0, limit=1_000_000):
        if event.type == "run.started" and event.payload.get("run_id") == run_id:
            process = event.payload.get("process")
    return process if isinstance(process, Mapping) else None


def recover(
    store: ControlStore,
    bus: CommandBus,
    *,
    inspector: ProcessInspector | None = None,
    clock=utc_now,
) -> RecoveryReport:
    inspector = inspector or SystemProcessInspector()
    report = RecoveryReport()

    for effect in store.effects("running"):
        if effect.kind == "provider.turn.start":
            run_id = str(effect.payload.get("run_id"))
            process = _started_process(store, run_id)
            if process:
                pid, pgid, started_at = process.get("pid"), process.get("pgid"), process.get("started_at")
                if (
                    isinstance(pid, int)
                    and isinstance(pgid, int)
                    and isinstance(started_at, str)
                    and inspector.is_same_process(pid, started_at)
                ):
                    inspector.terminate_group(pgid)
                    report.terminated_groups.append(pgid)
            bus.dispatch_internal(
                "run.finished",
                {"run_id": run_id, "status": "interrupted", "reason": RESTART_REASON},
                effect_result_command_id(effect.effect_id, "finished"),
            )
            report.interrupted_runs.append(run_id)
        store.finish_effect(effect.effect_id, status="retired", now=clock(), error=RESTART_REASON)
        report.retired_effects.append(effect.effect_id)

    for run in store.projections("run"):
        if run["status"] in {"starting", "running"} and run["id"] not in report.interrupted_runs:
            bus.dispatch_internal(
                "run.finished",
                {"run_id": run["id"], "status": "interrupted", "reason": RESTART_REASON},
                effect_result_command_id(f"recovery:{run['id']}", "finished"),
            )
            report.interrupted_runs.append(str(run["id"]))
    return report
