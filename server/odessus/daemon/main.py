"""odessusd process: open state, recover, then serve RPC and run effects until stopped."""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Mapping

from odessus.daemon.auth import LEGACY_OPERATOR_KEY_FILE, load_or_create_operator_key
from odessus.daemon.bus import CommandBus
from odessus.daemon.effects import EffectWorker, TurnRunner
from odessus.daemon.recovery import recover
from odessus.daemon.rpc import DaemonServer
from odessus.daemon.scheduler import Scheduler, SchedulerLimits, system_memory_pressure
from odessus.daemon.secret_store import SecretStore, default_secret_store
from odessus.daemon.store import ControlStore
from odessus.daemon.trusted_host import TrustedHostRunner


RunnerFactory = Callable[[ControlStore, Path], Mapping[str, TurnRunner]]


DEFAULT_STATE_DIR = Path.home() / ".odessus"
SOCKET_NAME = "odessusd.sock"


def default_socket_path(state_dir: Path = DEFAULT_STATE_DIR) -> Path:
    return state_dir / "run" / SOCKET_NAME


def _log(record: Mapping[str, object]) -> None:
    print(json.dumps(dict(record), sort_keys=True), file=sys.stderr, flush=True)


def serve(
    state_dir: Path,
    *,
    socket_path: Path | None = None,
    runners: Mapping[str, TurnRunner] | RunnerFactory | None = None,
    stop: threading.Event | None = None,
    secret_store: SecretStore | None = None,
    limits: SchedulerLimits | None = None,
) -> int:
    state_dir = state_dir.expanduser()
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    socket_path = socket_path or default_socket_path(state_dir)
    stop = stop or threading.Event()
    secret_store = secret_store or default_secret_store(state_dir)

    store = ControlStore(state_dir / "control.sqlite")
    bus = CommandBus(store)
    key = load_or_create_operator_key(secret_store, legacy_path=state_dir / LEGACY_OPERATOR_KEY_FILE)
    report = recover(store, bus)
    _log({"event": "recovered", **asdict(report)})

    runners = dict(runners(store, state_dir) if callable(runners) else runners or {})
    scheduler = Scheduler(store, limits, pressure=system_memory_pressure)
    worker = EffectWorker(store, bus, runners, scheduler=scheduler)
    server = DaemonServer(
        socket_path, store=store, bus=bus, operator_key=key, scheduler_state=worker.scheduler_state
    )
    server.start()
    worker.start()
    _log(
        {
            "event": "ready",
            "pid": os.getpid(),
            "socket": str(socket_path),
            "execution_targets": sorted(runners),
            "secret_store": secret_store.kind,
            "limits": scheduler.limits.as_dict(),
            "last_sequence": store.last_sequence(),
        }
    )
    try:
        stop.wait()
    finally:
        server.stop()
        worker.stop(interrupt_running=True)
        store.close()
        _log({"event": "stopped"})
    return 0


def run_from_cli(state_dir: Path, socket_path: Path | None, secret_store_kind: str | None = None) -> int:
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    secret_store = default_secret_store(state_dir.expanduser(), secret_store_kind)
    return serve(state_dir, socket_path=socket_path, runners=default_runners, stop=stop, secret_store=secret_store)


def default_runners(store: ControlStore, state_dir: Path) -> dict[str, TurnRunner]:
    # Seatbelt and the agent adapters arrive in Phase 3; until then seatbelt
    # runs fail with "not available yet" and never fall back to trusted_host.
    # trusted_host runs only threads that chose it, after a per-run approval.
    return {
        "trusted_host": TrustedHostRunner(
            store, workspaces_root=state_dir / "workspaces", runs_root=state_dir / "runs"
        )
    }
