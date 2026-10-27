"""Client authentication for the daemon socket.

Two checks apply:

1. Peer uid. Only processes running as the daemon's own user may connect
   (``LOCAL_PEERCRED`` on the Unix socket).
2. Operator proof. Agents also run as that user, so ``operator`` methods
   (approve, land, change policy, ...) additionally need an HMAC over the
   method, command id, and params, made with the operator key. Each proof is
   bound to a single command id, so replaying it only replays the receipt.

The key lives in the daemon's secret store: the macOS Keychain by default
(see ``secret_store``). A key left in the older ``operator.key`` file is
moved into the store once, then the file is removed. Phase 4 restricts the
Keychain item's access list to the signed Odessus app.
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

from odessus.daemon.secret_store import SecretStore


OPERATOR_KEY_NAME = "operator-key"
LEGACY_OPERATOR_KEY_FILE = "operator.key"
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


def _read_legacy_key(path: Path) -> bytes:
    info = path.stat()
    if info.st_mode & 0o077:
        raise AuthError(f"{path} must be readable only by its owner (chmod 600)")
    if info.st_uid != os.getuid():
        raise AuthError(f"{path} must be owned by the daemon's user")
    return _decode_key(path.read_text(encoding="ascii"), str(path))


def _decode_key(value: str, where: str) -> bytes:
    try:
        key = bytes.fromhex(value.strip())
    except ValueError as error:
        raise AuthError(f"{where} does not hold a hex key") from error
    if len(key) != 32:
        raise AuthError(f"{where} does not hold a 32-byte key")
    return key


def load_operator_key(store: SecretStore) -> bytes:
    """The existing operator key, for clients. Never creates one."""
    value = store.get(OPERATOR_KEY_NAME)
    if value is None:
        raise AuthError(f"no operator key in the {store.kind} secret store; start the daemon first")
    return _decode_key(value, f"{store.kind} {OPERATOR_KEY_NAME}")


def load_or_create_operator_key(store: SecretStore, *, legacy_path: Path | None = None) -> bytes:
    """The daemon's operator key, created on first start.

    A key found in ``legacy_path`` (the Phase 1 file) is moved into the store,
    and the file is removed only after the store hands the same key back.
    """
    value = store.get(OPERATOR_KEY_NAME)
    if value is not None:
        return _decode_key(value, f"{store.kind} {OPERATOR_KEY_NAME}")
    legacy = legacy_path if legacy_path is not None and legacy_path.exists() else None
    key = _read_legacy_key(legacy) if legacy else secrets.token_bytes(32)
    store.set(OPERATOR_KEY_NAME, key.hex())
    if load_operator_key(store) != key:
        raise AuthError(f"the {store.kind} secret store did not keep the operator key")
    if legacy:
        legacy.unlink()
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
