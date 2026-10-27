"""Client authentication for the daemon socket.

Two checks apply:

1. Peer uid. Only processes running as the daemon's own user may connect
   (``LOCAL_PEERCRED`` on the Unix socket).
2. Operator proof. Agents also run as that user, so ``operator`` methods
   (approve, land, change policy, ...) additionally need an HMAC over the
   method, command id, and params, made with the operator key. Each proof is
   bound to a single command id, so replaying it only replays the receipt.

Phase 1 keeps the key in an owner-only file under ``~/.odessus`` (which the
Seatbelt profile denies to agents). Phase 4 moves it into a Keychain item
whose access list contains only the signed Odessus app.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import socket
import struct
from pathlib import Path
from typing import Mapping


DEFAULT_OPERATOR_KEY_PATH = Path.home() / ".odessus" / "operator.key"
_SOL_LOCAL = 0
_LOCAL_PEERCRED = 0x001
_LOCAL_PEERPID = 0x002
_XUCRED = struct.Struct("=IIh2x16I")


class AuthError(Exception):
    pass


def peer_uid(connection: socket.socket) -> int:
    """The uid of the process on the other end of a Unix socket (macOS)."""
    raw = connection.getsockopt(_SOL_LOCAL, _LOCAL_PEERCRED, _XUCRED.size)
    _version, uid, *_rest = _XUCRED.unpack(raw[: _XUCRED.size])
    return uid


def peer_pid(connection: socket.socket) -> int | None:
    try:
        return struct.unpack("=i", connection.getsockopt(_SOL_LOCAL, _LOCAL_PEERPID, 4))[0]
    except OSError:
        return None


def load_or_create_operator_key(path: Path = DEFAULT_OPERATOR_KEY_PATH) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        stat = path.stat()
    except FileNotFoundError:
        key = secrets.token_bytes(32)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(key.hex().encode("ascii"))
        return key
    if stat.st_mode & 0o077:
        raise AuthError(f"{path} must be readable only by its owner (chmod 600)")
    if stat.st_uid != os.getuid():
        raise AuthError(f"{path} must be owned by the daemon's user")
    key = bytes.fromhex(path.read_text(encoding="ascii").strip())
    if len(key) != 32:
        raise AuthError(f"{path} does not hold a 32-byte key")
    return key


def _canonical(method: str, command_id: str, params: Mapping[str, object]) -> bytes:
    body = {key: value for key, value in params.items() if key not in {"operator_proof", "command_id"}}
    return json.dumps(
        {"method": method, "command_id": command_id, "params": body},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def operator_proof(key: bytes, method: str, command_id: str, params: Mapping[str, object]) -> str:
    digest = hmac.new(key, _canonical(method, command_id, params), hashlib.sha256).hexdigest()
    return f"hmac-sha256:{digest}"


def verify_operator_proof(
    key: bytes, method: str, command_id: str, params: Mapping[str, object], proof: object
) -> bool:
    if not isinstance(proof, str):
        return False
    expected = operator_proof(key, method, command_id, params)
    return hmac.compare_digest(expected.encode("ascii"), proof.encode("ascii", errors="replace"))
