"""Serialized, idempotent command dispatch.

One command is decided and committed at a time. A command id that has been
seen before returns its stored receipt without deciding again, so clients can
safely retry after a dropped connection. Subscribers are notified only after
the transaction commits.
"""

from __future__ import annotations

import json
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from odessus.daemon.domain import INTERNAL_COMMANDS, PUBLIC_COMMANDS, Context, DomainError
from odessus.daemon.store import ControlStore, Receipt, StoredEvent


CONTRACTS_METHODS = Path(__file__).resolve().parents[3] / "contracts" / "rpc" / "methods.json"
EFFECT_RESULT_NAMESPACE = uuid.UUID("0d7c5e9a-4f1b-4a6e-8b2d-3c9e1f5a7b60")

Listener = Callable[[list[StoredEvent]], None]


def load_method_kinds(path: Path = CONTRACTS_METHODS) -> dict[str, str]:
    registry = json.loads(path.read_text(encoding="utf-8"))
    return {method["name"]: method["kind"] for method in registry["methods"]}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def effect_result_command_id(effect_id: str, phase: str) -> str:
    """Deterministic id so a retried effect can't record its result twice."""
    return str(uuid.uuid5(EFFECT_RESULT_NAMESPACE, f"{effect_id}:{phase}"))


@dataclass(frozen=True, slots=True)
class DispatchResult:
    receipt: Receipt
    events: list[StoredEvent]
    replayed: bool


class CommandBus:
    def __init__(
        self,
        store: ControlStore,
        *,
        clock: Callable[[], str] = utc_now,
        new_id: Callable[[], str] = lambda: str(uuid.uuid4()),
        method_kinds: Mapping[str, str] | None = None,
    ) -> None:
        self._store = store
        self._clock = clock
        self._new_id = new_id
        self._lock = threading.Lock()
        self._listeners: list[Listener] = []
        self.method_kinds = dict(method_kinds if method_kinds is not None else load_method_kinds())
        for name in PUBLIC_COMMANDS:
            self.method_kinds.setdefault(name, "command")

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def dispatch(self, method: str, params: Mapping[str, object], command_id: str) -> DispatchResult:
        handler = PUBLIC_COMMANDS.get(method)
        if handler is None:
            raise DomainError("unknown_method", f"unknown command: {method}")
        return self._run(method, handler, params, command_id)

    def dispatch_internal(self, method: str, params: Mapping[str, object], command_id: str) -> DispatchResult:
        return self._run(method, INTERNAL_COMMANDS[method], params, command_id)

    def _run(self, method, handler, params, command_id: str) -> DispatchResult:
        try:
            uuid.UUID(command_id)
        except (TypeError, ValueError) as error:
            raise DomainError("invalid_params", "command_id must be a UUID") from error
        with self._lock:
            existing = self._store.receipt(command_id)
            if existing is not None:
                if existing.method != method:
                    raise DomainError("command_id_reused", "command_id was already used for another method")
                return DispatchResult(existing, [], replayed=True)
            ctx = Context(now=self._clock(), new_id=self._new_id)
            decision = handler(self._store, params, ctx)
            receipt, events = self._store.commit(
                command_id=command_id,
                method=method,
                occurred_at=ctx.now,
                events=decision.events,
                projections=decision.projections,
                effects=decision.effects,
                result=decision.result,
            )
        if events:
            for listener in list(self._listeners):
                try:
                    listener(events)
                except Exception:  # a broken subscriber must not break the command
                    pass
        return DispatchResult(receipt, events, replayed=False)
