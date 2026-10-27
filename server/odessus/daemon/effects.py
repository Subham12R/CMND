"""Effect worker: performs outbox effects after their intent has committed.

Each execution target has a ``TurnRunner``. Starting a turn records
``run.started`` (with the process identity recovery needs), the runner reports
output as ``run.output`` while the turn runs, and a waiter thread records
``run.finished`` when it ends. All of them use command ids derived from the
effect id, so a retried effect can't record them twice. An
execution target with no runner yet fails the run with a clear reason; it
never falls back to another target.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable, Mapping, Protocol

from odessus.daemon.evidence import OutputReport, Stream
from odessus.daemon.scheduler import ActiveTurn, Scheduler, SchedulerLimits

from odessus.daemon.bus import CommandBus, effect_result_command_id, utc_now
from odessus.daemon.domain import TERMINAL_RUN_STATES
from odessus.daemon.store import ControlStore, Effect


DEFAULT_MAX_ACTIVE_TURNS = 3


@dataclass(frozen=True, slots=True)
class TurnOutcome:
    status: str  # completed | failed | interrupted
    exit_code: int | None = None
    reason: str | None = None


class RunningTurn(Protocol):
    isolation_mode: str
    process: Mapping[str, object] | None

    def wait(self) -> TurnOutcome: ...

    def interrupt(self) -> None: ...


class TurnRunner(Protocol):
    def start(self, payload: Mapping[str, object], *, output: OutputReport | None = None) -> RunningTurn: ...


class _OutputReporter:
    """Records ``run.output`` events, never before the run's ``run.started``."""

    def __init__(self, bus: CommandBus, effect_id: str, run_id: str) -> None:
        self._bus = bus
        self._effect_id = effect_id
        self._run_id = run_id
        self.started = threading.Event()

    def __call__(self, stream: Stream, offset: int, length: int, text: str, truncated: bool) -> None:
        self.started.wait(timeout=10)
        try:
            self._bus.dispatch_internal(
                "run.output",
                {
                    "run_id": self._run_id,
                    "stream": stream,
                    "offset": offset,
                    "length": length,
                    "text": text,
                    "truncated": truncated,
                },
                effect_result_command_id(self._effect_id, f"output:{stream}:{offset}"),
            )
        except Exception:  # evidence is also on disk; a failed event must not stop the turn
            pass


class RunnerUnavailable(RuntimeError):
    pass


class EffectWorker:
    def __init__(
        self,
        store: ControlStore,
        bus: CommandBus,
        runners: Mapping[str, TurnRunner],
        *,
        clock: Callable[[], str] = utc_now,
        max_active_turns: int = DEFAULT_MAX_ACTIVE_TURNS,
        scheduler: Scheduler | None = None,
    ) -> None:
        if max_active_turns <= 0:
            raise ValueError("max_active_turns must be positive")
        self._store = store
        self._bus = bus
        self._runners = dict(runners)
        self._clock = clock
        self.scheduler = scheduler or Scheduler(store, SchedulerLimits(global_limit=max_active_turns))
        self._active: dict[str, RunningTurn] = {}
        self._active_meta: dict[str, ActiveTurn] = {}
        self._waiters: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._loop: threading.Thread | None = None
        bus.subscribe(lambda events: self._wake.set())

    # --- lifecycle ------------------------------------------------------

    def start(self) -> None:
        self._loop = threading.Thread(target=self._run_forever, name="odessus-effects", daemon=True)
        self._loop.start()

    def stop(self, *, interrupt_running: bool = True) -> None:
        self._stopping.set()
        self._wake.set()
        if interrupt_running:
            with self._lock:
                turns = list(self._active.values())
            for turn in turns:
                try:
                    turn.interrupt()
                except Exception:
                    pass
        if self._loop is not None:
            self._loop.join(timeout=5)
        for waiter in list(self._waiters.values()):
            waiter.join(timeout=5)

    def _run_forever(self) -> None:
        while not self._stopping.is_set():
            if not self.run_once():
                self._wake.wait(timeout=1.0)
                self._wake.clear()

    def active_run_ids(self) -> set[str]:
        with self._lock:
            return set(self._active)

    def _active_turns(self) -> list[ActiveTurn]:
        with self._lock:
            return list(self._active_meta.values())

    def scheduler_state(self) -> dict[str, object]:
        return self.scheduler.state(self._active_turns(), self._runners)

    # --- work -----------------------------------------------------------

    def run_once(self) -> bool:
        """Handle one pending effect. Returns False when there was nothing to do."""
        effect = self._store.claim_effect(self._clock(), kinds=("provider.turn.interrupt",))
        if effect is None:
            admitted = self.scheduler.next(self._active_turns(), self._runners)
            if admitted is None:
                return False  # nothing queued, or everything queued is waiting on a limit
            effect = self._store.claim_effect_by_id(admitted.effect_id, self._clock())
            if effect is None:
                return True  # retired or claimed meanwhile; look again
        if effect is None:
            return False
        try:
            if effect.kind == "provider.turn.start":
                self._start_turn(effect)
            elif effect.kind == "provider.turn.interrupt":
                self._interrupt_turn(effect)
            else:
                self._store.finish_effect(effect.effect_id, status="failed", now=self._clock(), error="unknown effect kind")
        except Exception as error:  # observable failure, never a crashed worker
            self._store.finish_effect(
                effect.effect_id, status="failed", now=self._clock(), error=f"{type(error).__name__}: {error}"
            )
        return True

    def drain(self, *, timeout: float = 10.0) -> None:
        """Run effects until none are pending and no turn is active (for tests and shutdown)."""
        deadline = threading.Event()
        timer = threading.Timer(timeout, deadline.set)
        timer.start()
        try:
            while not deadline.is_set():
                worked = self.run_once()
                with self._lock:
                    waiters = list(self._waiters.values())
                for waiter in waiters:
                    waiter.join(timeout=0.05)
                with self._lock:
                    busy = bool(self._waiters)
                if not worked and not busy and not self._store.effects("pending"):
                    return
            raise TimeoutError("effects did not drain in time")
        finally:
            timer.cancel()

    def _finish_run(self, effect: Effect, outcome: TurnOutcome) -> None:
        self._bus.dispatch_internal(
            "run.finished",
            {
                "run_id": effect.payload["run_id"],
                "status": outcome.status,
                "exit_code": outcome.exit_code,
                "reason": outcome.reason,
            },
            effect_result_command_id(effect.effect_id, "finished"),
        )

    def _start_turn(self, effect: Effect) -> None:
        run_id = str(effect.payload["run_id"])
        run = self._store.projection("run", run_id)
        if run is None or run["status"] in TERMINAL_RUN_STATES:
            self._store.finish_effect(effect.effect_id, status="completed", now=self._clock(), error="run already finished")
            return
        target = str(effect.payload.get("execution_target"))
        runner = self._runners.get(target)
        if runner is None:
            reason = f"execution target {target!r} is not available yet"
            self._finish_run(effect, TurnOutcome("failed", reason=reason))
            self._store.finish_effect(effect.effect_id, status="failed", now=self._clock(), error=reason)
            return
        reporter = _OutputReporter(self._bus, effect.effect_id, run_id)
        try:
            turn = runner.start(effect.payload, output=reporter)
        except RunnerUnavailable as error:
            self._finish_run(effect, TurnOutcome("failed", reason=str(error)))
            self._store.finish_effect(effect.effect_id, status="failed", now=self._clock(), error=str(error))
            return

        with self._lock:
            self._active[run_id] = turn
            self._active_meta[run_id] = ActiveTurn(run_id, target, self.scheduler.plan_of(effect.payload))
        self._bus.dispatch_internal(
            "run.started",
            {"run_id": run_id, "isolation_mode": turn.isolation_mode, "process": dict(turn.process or {})},
            effect_result_command_id(effect.effect_id, "started"),
        )
        reporter.started.set()
        waiter = threading.Thread(
            target=self._await_turn, args=(effect, turn), name=f"odessus-turn-{run_id}", daemon=True
        )
        with self._lock:
            self._waiters[run_id] = waiter
        waiter.start()

    def _await_turn(self, effect: Effect, turn: RunningTurn) -> None:
        run_id = str(effect.payload["run_id"])
        try:
            try:
                outcome = turn.wait()
            except Exception as error:
                outcome = TurnOutcome("failed", reason=f"{type(error).__name__}: {error}")
            self._finish_run(effect, outcome)
            self._store.finish_effect(effect.effect_id, status="completed", now=self._clock())
        finally:
            with self._lock:
                self._active.pop(run_id, None)
                self._active_meta.pop(run_id, None)
                self._waiters.pop(run_id, None)
            self._wake.set()

    def _interrupt_turn(self, effect: Effect) -> None:
        run_id = str(effect.payload["run_id"])
        with self._lock:
            turn = self._active.get(run_id)
        if turn is not None:
            turn.interrupt()
            self._store.finish_effect(effect.effect_id, status="completed", now=self._clock())
            return
        # Not started yet: retire its start effect and record the interruption.
        for pending in self._store.effects("pending"):
            if pending.kind == "provider.turn.start" and pending.payload.get("run_id") == run_id:
                self._store.finish_effect(pending.effect_id, status="retired", now=self._clock(), error="interrupted before start")
                self._finish_run(pending, TurnOutcome("interrupted", reason="interrupted before start"))
        self._store.finish_effect(effect.effect_id, status="completed", now=self._clock())
