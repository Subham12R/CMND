from __future__ import annotations

import os
import stat
from pathlib import Path


DEFAULT_SECRETS_PATH = Path("~/.odessus/secrets.env")


class SecretsError(ValueError):
    """The local secret store cannot be used safely."""


def default_secrets_path() -> Path:
    override = os.environ.get("ODESSUS_SECRETS_FILE")
    if override:
        return Path(override).expanduser()
    return DEFAULT_SECRETS_PATH.expanduser()


def load_secrets(path: Path | None = None) -> dict[str, str]:
    """Load KEY=VALUE pairs from the local store.

    The store is user-owned and must be private: a file readable by group or
    others is refused outright rather than silently trusted.
    """
    file_path = path or default_secrets_path()

    try:
        mode = file_path.stat().st_mode
    except FileNotFoundError as error:
        raise SecretsError(f"secrets file not found: {file_path}") from error

    if mode & (stat.S_IRGRP | stat.S_IWGRP | stat.S_IROTH | stat.S_IWOTH):
        raise SecretsError(
            f"secrets file {file_path} is readable by group/others; "
            f"run: chmod 600 {file_path}"
        )

    secrets: dict[str, str] = {}
    for lineno, raw in enumerate(
        file_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue

        if "=" not in line:
            raise SecretsError(f"{file_path}:{lineno}: expected KEY=VALUE")

        key, _, value = line.partition("=")
        key = key.strip()
        if not key or " " in key:
            raise SecretsError(f"{file_path}:{lineno}: invalid key {key!r}")
        if key in secrets:
            raise SecretsError(f"{file_path}:{lineno}: duplicate key {key!r}")

        secrets[key] = value.strip()

    return secrets
