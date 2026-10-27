"""odessusd process: open state, recover, then serve RPC and run effects until stopped."""

from __future__ import annotations

import json
import os
import signal
import sys
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Mapping

from odessus.daemon.auth import load_or_create_operator_key
from odessus.daemon.bus import CommandBus
from odessus.daemon.effects import EffectWorker, TurnRunner
from odessus.daemon.recovery import recover
from odessus.daemon.rpc import DaemonServer
from odessus.daemon.store import ControlStore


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
    runners: Mapping[str, TurnRunner] | None = None,
    stop: threading.Event | None = None,
) -> int:
    state_dir = state_dir.expanduser()
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    socket_path = socket_path or default_socket_path(state_dir)
    stop = stop or threading.Event()

    store = ControlStore(state_dir / "control.sqlite")
    bus = CommandBus(store)
    key = load_or_create_operator_key(state_dir / "operator.key")
    report = recover(store, bus)
    _log({"event": "recovered", **asdict(report)})

    worker = EffectWorker(store, bus, dict(runners or {}))
    server = DaemonServer(socket_path, store=store, bus=bus, operator_key=key)
    server.start()
    worker.start()
    _log(
        {
            "event": "ready",
            "pid": os.getpid(),
            "socket": str(socket_path),
            "execution_targets": sorted((runners or {}).keys()),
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


def run_from_cli(state_dir: Path, socket_path: Path | None) -> int:
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    # No execution targets are wired yet: seatbelt and the agent adapters arrive
    # in Phase 3, so runs fail with "not available yet" instead of falling back.
    return serve(state_dir, socket_path=socket_path, runners={}, stop=stop)
