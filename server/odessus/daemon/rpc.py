"""JSON-RPC 2.0 over a Unix socket, newline-delimited.

Methods:

- ``ping``: protocol version.
- ``snapshot``: every projection plus ``snapshot_sequence``.
- ``scheduler``: admission limits, memory pressure, running turns, and the
  queue in order with what each turn is waiting on.
- ``subscribe {cursor}``: stream ``events`` notifications for every event with
  sequence > cursor. A commit only *wakes* the subscription; the sender then
  reads ``events_after(last_sent)`` from the store, so delivery is ordered,
  gap-free, and duplicate-free even when commands commit concurrently.
- every ``command`` / ``operator`` method in ``contracts/rpc/methods.json``
  that the domain implements; ``params.command_id`` (a UUID) is required, and
  operator methods also require ``params.operator_proof``.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import uuid
from pathlib import Path
from typing import Callable, Mapping

from odessus.daemon.auth import peer_uid, verify_operator_proof
from odessus.daemon.bus import CommandBus
from odessus.daemon.domain import PUBLIC_COMMANDS, DomainError
from odessus.daemon.store import ControlStore


PROTOCOL_VERSION = 2
MAX_REQUEST_BYTES = 1024 * 1024
EVENT_BATCH = 200

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
DOMAIN_ERROR = -32000
OPERATOR_PROOF_REQUIRED = -32001
INTERNAL_ERROR = -32603


class _RpcError(Exception):
    def __init__(self, code: int, message: str, data: Mapping[str, object] | None = None) -> None:
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


class _Connection:
    def __init__(self, server: "DaemonServer", sock: socket.socket) -> None:
        self.server = server
        self.sock = sock
        self.write_lock = threading.Lock()
        self.closed = threading.Event()
        self.subscriptions: list[threading.Thread] = []

    def send(self, message: Mapping[str, object]) -> None:
        data = (json.dumps(message, separators=(",", ":")) + "\n").encode("utf-8")
        with self.write_lock:
            if self.closed.is_set():
                return
            try:
                self.sock.sendall(data)
            except OSError:
                self.close()

    def close(self) -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    def serve(self) -> None:
        buffer = b""
        try:
            while not self.closed.is_set():
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if line.strip():
                        self.send(self.server.handle_line(self, line))
                if len(buffer) > MAX_REQUEST_BYTES:
                    self.send(_error(None, INVALID_REQUEST, "request exceeds 1 MiB"))
                    break
        except OSError:
            pass
        finally:
            self.close()


def _error(request_id, code: int, message: str, data: Mapping[str, object] | None = None) -> dict[str, object]:
    error: dict[str, object] = {"code": code, "message": message}
    if data is not None:
        error["data"] = dict(data)
    return {"jsonrpc": "2.0", "id": request_id if isinstance(request_id, str) else None, "error": error}


class DaemonServer:
    def __init__(
        self,
        socket_path: Path,
        *,
        store: ControlStore,
        bus: CommandBus,
        operator_key: bytes,
        scheduler_state: Callable[[], Mapping[str, object]] | None = None,
    ) -> None:
        self.socket_path = socket_path
        self._scheduler_state = scheduler_state
        self._store = store
        self._bus = bus
        self._operator_key = operator_key
        self._listener: socket.socket | None = None
        self._connections: set[_Connection] = set()
        self._lock = threading.Lock()
        self._accept_thread: threading.Thread | None = None
        self._stopping = threading.Event()

    # --- lifecycle ------------------------------------------------------

    def start(self) -> None:
        directory = self.socket_path.parent
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        directory.chmod(0o700)
        if self.socket_path.exists():
            if _socket_is_live(self.socket_path):
                raise RuntimeError(f"another daemon is listening on {self.socket_path}")
            self.socket_path.unlink()
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            listener.bind(str(self.socket_path))
        finally:
            os.umask(old_umask)
        self.socket_path.chmod(0o600)
        listener.listen(16)
        self._listener = listener
        self._accept_thread = threading.Thread(target=self._accept_loop, name="odessus-rpc-accept", daemon=True)
        self._accept_thread.start()

    def stop(self) -> None:
        self._stopping.set()
        if self._listener is not None:
            try:
                self._listener.close()
            except OSError:
                pass
        with self._lock:
            connections = list(self._connections)
        for connection in connections:
            connection.close()
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2)
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass

    def _accept_loop(self) -> None:
        assert self._listener is not None
        while not self._stopping.is_set():
            try:
                sock, _ = self._listener.accept()
            except OSError:
                return
            try:
                if peer_uid(sock) != os.getuid():
                    sock.close()
                    continue
            except OSError:
                sock.close()
                continue
            connection = _Connection(self, sock)
            with self._lock:
                self._connections.add(connection)
            threading.Thread(target=self._serve, args=(connection,), name="odessus-rpc-conn", daemon=True).start()

    def _serve(self, connection: _Connection) -> None:
        try:
            connection.serve()
        finally:
            with self._lock:
                self._connections.discard(connection)

    # --- requests -------------------------------------------------------

    def handle_line(self, connection: _Connection, line: bytes) -> dict[str, object]:
        try:
            request = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return _error(None, PARSE_ERROR, "invalid JSON")
        if not isinstance(request, dict):
            return _error(None, INVALID_REQUEST, "request must be an object")
        request_id = request.get("id")
        method = request.get("method")
        params = request.get("params", {})
        if request.get("jsonrpc") != "2.0" or not isinstance(request_id, str) or not isinstance(method, str):
            return _error(request_id, INVALID_REQUEST, "jsonrpc 2.0 request with string id and method required")
        if not isinstance(params, dict):
            return _error(request_id, INVALID_PARAMS, "params must be an object")
        try:
            result = self._dispatch(connection, method, params)
        except _RpcError as error:
            return _error(request_id, error.code, error.message, error.data)
        except DomainError as error:
            return _error(request_id, DOMAIN_ERROR, error.message, {"code": error.code})
        except Exception as error:  # never crash a connection on a bug
            return _error(request_id, INTERNAL_ERROR, f"{type(error).__name__}")
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _dispatch(self, connection: _Connection, method: str, params: dict) -> object:
        if method == "ping":
            return {"protocol_version": PROTOCOL_VERSION}
        if method == "snapshot":
            return self._store.snapshot().to_document()
        if method == "subscribe":
            return self._subscribe(connection, params)
        if method == "scheduler":
            if self._scheduler_state is None:
                raise _RpcError(METHOD_NOT_FOUND, "this daemon has no scheduler")
            return dict(self._scheduler_state())
        kind = self._bus.method_kinds.get(method)
        if kind not in {"command", "operator"} or method not in PUBLIC_COMMANDS:
            raise _RpcError(METHOD_NOT_FOUND, f"unknown method: {method}")
        command_id = params.get("command_id")
        if not isinstance(command_id, str):
            raise _RpcError(INVALID_PARAMS, "params.command_id (UUID) is required")
        if kind == "operator" and not verify_operator_proof(
            self._operator_key, method, command_id, params, params.get("operator_proof")
        ):
            raise _RpcError(OPERATOR_PROOF_REQUIRED, f"{method} requires a valid operator proof")
        body = {key: value for key, value in params.items() if key not in {"command_id", "operator_proof"}}
        dispatched = self._bus.dispatch(method, body, command_id)
        return {
            "result": dict(dispatched.receipt.result),
            "last_sequence": dispatched.receipt.last_sequence,
            "replayed": dispatched.replayed,
        }

    def _subscribe(self, connection: _Connection, params: dict) -> dict[str, object]:
        cursor = params.get("cursor", 0)
        if not isinstance(cursor, int) or isinstance(cursor, bool) or cursor < 0:
            raise _RpcError(INVALID_PARAMS, "cursor must be a non-negative integer")
        subscription_id = str(uuid.uuid4())
        wake = threading.Event()
        wake.set()  # deliver the backlog immediately
        unsubscribe = self._bus.subscribe(lambda events: wake.set())

        def pump() -> None:
            last_sent = cursor
            try:
                while not connection.closed.is_set():
                    wake.wait(timeout=1.0)
                    wake.clear()
                    while not connection.closed.is_set():
                        events = self._store.events_after(last_sent, limit=EVENT_BATCH)
                        if not events:
                            break
                        connection.send(
                            {
                                "jsonrpc": "2.0",
                                "method": "events",
                                "params": {
                                    "subscription_id": subscription_id,
                                    "events": [event.to_document() for event in events],
                                },
                            }
                        )
                        last_sent = events[-1].sequence
            finally:
                unsubscribe()

        if connection.subscriptions:
            unsubscribe()
            raise _RpcError(INVALID_REQUEST, "one subscription per connection")
        thread = threading.Thread(target=pump, name="odessus-rpc-subscription", daemon=True)
        connection.subscriptions.append(thread)
        # Notifications may arrive before this response; clients route every
        # `events` notification on a connection to its single subscription.
        thread.start()
        return {"subscription_id": subscription_id, "cursor": cursor}


def _socket_is_live(path: Path) -> bool:
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(0.5)
    try:
        probe.connect(str(path))
        return True
    except OSError:
        return False
    finally:
        probe.close()
