"""Where the daemon keeps its secrets: the macOS Keychain by default.

``KeychainSecretStore`` stores each secret as a generic password (service
``dev.odessus.daemon``) through ``/usr/bin/security``. Values are written by
piping the command into ``security -i`` on stdin, so they never appear in a
process's argv. Each state directory gets its own accounts, so a scratch
daemon never shares keys with the real one.

Phase 1 limit: an item created by ``security`` trusts ``security`` itself,
so any process running as this user can still read it, much like a 0600
file. Phase 4 moves the operator key to an item restricted to the signed app.

``FileSecretStore`` (0600 files in a 0700 directory) is for tests and
non-macOS hosts. It is chosen only explicitly or off macOS, never as a quiet
fallback when the Keychain is locked or refuses access.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Protocol


KEYCHAIN_SERVICE = "dev.odessus.daemon"
SECURITY = "/usr/bin/security"
SECRET_STORE_ENV = "ODESSUS_SECRET_STORE"
STORE_KINDS = ("keychain", "file")
_NOT_FOUND = 44
NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
# Tokens, hex and base64 only: nothing that needs quoting on the security -i line.
VALUE = re.compile(r"^[A-Za-z0-9._~+/=:-]{1,4096}$")


class SecretStoreError(RuntimeError):
    pass


class SecretStore(Protocol):
    kind: str

    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> bool: ...


def _check_name(name: str) -> None:
    if not NAME.match(name):
        raise SecretStoreError(f"invalid secret name {name!r}")


def _check_value(value: str) -> None:
    if not isinstance(value, str) or not VALUE.match(value):
        raise SecretStoreError("secret values must be 1-4096 token characters (letters, digits, ._~+/=:-)")


Runner = Callable[..., subprocess.CompletedProcess]


class KeychainSecretStore:
    kind = "keychain"

    def __init__(self, scope: Path, *, security: str = SECURITY, runner: Runner = subprocess.run) -> None:
        self._scope = hashlib.sha256(str(scope.expanduser().resolve()).encode()).hexdigest()[:16]
        self._security = security
        self._run = runner

    def account(self, name: str) -> str:
        return f"{name}@{self._scope}"

    def get(self, name: str) -> str | None:
        _check_name(name)
        completed = self._security_call(
            ["find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", self.account(name), "-w"]
        )
        if completed.returncode == _NOT_FOUND:
            return None
        self._raise_for(completed, f"read {name}")
        return completed.stdout.strip()

    def set(self, name: str, value: str) -> None:
        _check_name(name)
        _check_value(value)
        line = (
            f'add-generic-password -U -s {KEYCHAIN_SERVICE} -a {self.account(name)} '
            f'-l "Odessus {name}" -w {value}\n'
        )
        completed = self._run(
            [self._security, "-i"], input=line, capture_output=True, text=True, timeout=30, check=False
        )
        self._raise_for(completed, f"store {name}")
        if self.get(name) != value:
            raise SecretStoreError(f"Keychain did not keep {name}")

    def delete(self, name: str) -> bool:
        _check_name(name)
        completed = self._security_call(["delete-generic-password", "-s", KEYCHAIN_SERVICE, "-a", self.account(name)])
        if completed.returncode == _NOT_FOUND:
            return False
        self._raise_for(completed, f"delete {name}")
        return True

    def _security_call(self, arguments: list[str]) -> subprocess.CompletedProcess:
        try:
            return self._run(
                [self._security, *arguments], capture_output=True, text=True, timeout=30, check=False
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise SecretStoreError(f"Keychain is unavailable: {error}") from error

    @staticmethod
    def _raise_for(completed: subprocess.CompletedProcess, action: str) -> None:
        # `security -i` reports a failed command on stderr but may still exit 0.
        failed = completed.returncode != 0 or "returned -" in (completed.stderr or "")
        if failed:
            detail = (completed.stderr or "").strip().splitlines()[-1:] or [f"exit {completed.returncode}"]
            raise SecretStoreError(f"Keychain could not {action}: {detail[0]}")


class FileSecretStore:
    kind = "file"

    def __init__(self, directory: Path) -> None:
        self._directory = directory.expanduser()

    def _path(self, name: str) -> Path:
        _check_name(name)
        return self._directory / name

    def get(self, name: str) -> str | None:
        path = self._path(name)
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        if info.st_mode & 0o077:
            raise SecretStoreError(f"{path} must be readable only by its owner (chmod 600)")
        if info.st_uid != os.getuid():
            raise SecretStoreError(f"{path} must be owned by the daemon's user")
        return path.read_text(encoding="ascii").strip()

    def set(self, name: str, value: str) -> None:
        _check_value(value)
        path = self._path(name)
        self._directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        staging = path.with_name(f".{name}.tmp")
        descriptor = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write(value)
        os.replace(staging, path)

    def delete(self, name: str) -> bool:
        try:
            self._path(name).unlink()
        except FileNotFoundError:
            return False
        return True


def default_secret_store(state_dir: Path, kind: str | None = None) -> SecretStore:
    kind = kind or os.environ.get(SECRET_STORE_ENV) or ("keychain" if sys.platform == "darwin" else "file")
    if kind == "keychain":
        if sys.platform != "darwin" or not Path(SECURITY).exists():
            raise SecretStoreError("the Keychain secret store needs macOS; use --secret-store file")
        return KeychainSecretStore(state_dir)
    if kind == "file":
        return FileSecretStore(state_dir / "secrets")
    raise SecretStoreError(f"unknown secret store {kind!r}; expected one of: {', '.join(STORE_KINDS)}")
