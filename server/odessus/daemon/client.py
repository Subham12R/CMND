"""Small blocking client for the daemon socket (CLI, tests, and the TUI bridge)."""

from __future__ import annotations

import itertools
import json
import socket
import threading
import uuid
from pathlib import Path
from typing import Callable, Mapping

from odessus.daemon.auth import operator_proof
from odessus.daemon.bus import load_method_kinds


class RpcCallError(Exception):
    def __init__(self, code: int, message: str, data: Mapping[str, object] | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.data = code, message, dict(data or {})


EventsCallback = Callable[[list[dict[str, object]]], None]


class DaemonClient:
    def __init__(self, socket_path: Path, *, operator_key: bytes | None = None, timeout: float = 10.0) -> None:
        self._sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._sock.connect(str(socket_path))
        self._operator_key = operator_key
        self._timeout = timeout
        self._ids = itertools.count(1)
        self._pending: dict[str, tuple[threading.Event, list]] = {}
        self._lock = threading.Lock()
        self._on_events: EventsCallback | None = None
        self._kinds = load_method_kinds()
        self._closed = threading.Event()
        self._reader = threading.Thread(target=self._read_loop, name="odessus-client", daemon=True)
        self._reader.start()

    def close(self) -> None:
        self._closed.set()
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._sock.close()

    def __enter__(self) -> DaemonClient:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _read_loop(self) -> None:
        buffer = b""
        while not self._closed.is_set():
            try:
                chunk = self._sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                self._handle(json.loads(line))
        self._closed.set()
        with self._lock:
            for event, slot in self._pending.values():
                slot.append({"error": {"code": -32099, "message": "connection closed"}})
                event.set()

    def _handle(self, message: dict) -> None:
        if message.get("method") == "events":
            callback = self._on_events
            if callback is not None:
                callback(message["params"]["events"])
            return
        with self._lock:
            waiter = self._pending.pop(str(message.get("id")), None)
        if waiter is not None:
            waiter[1].append(message)
            waiter[0].set()

    def request(self, method: str, params: Mapping[str, object] | None = None) -> object:
        request_id = str(next(self._ids))
        done, slot = threading.Event(), []
        with self._lock:
            self._pending[request_id] = (done, slot)
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": dict(params or {})}
        self._sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        if not done.wait(self._timeout):
            raise TimeoutError(f"{method} timed out")
        response = slot[0]
        if "error" in response:
            error = response["error"]
            raise RpcCallError(error["code"], error["message"], error.get("data"))
        return response["result"]

    def command(self, method: str, params: Mapping[str, object], *, command_id: str | None = None) -> dict:
        command_id = command_id or str(uuid.uuid4())
        body = {**dict(params), "command_id": command_id}
        if self._kinds.get(method) == "operator" and self._operator_key is not None:
            body["operator_proof"] = operator_proof(self._operator_key, method, command_id, params)
        return self.request(method, body)  # type: ignore[return-value]

    def subscribe(self, cursor: int, callback: EventsCallback) -> dict:
        self._on_events = callback
        return self.request("subscribe", {"cursor": cursor})  # type: ignore[return-value]
