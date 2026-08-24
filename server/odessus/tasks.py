from __future__ import annotations

import json
from pathlib import Path

from odessus.models import (
    FileSystemAccess,
    NetworkAccess,
    Sensitivity,
    TaskRequirements,
)


_ENUM_FIELDS = {
    "filesystem": FileSystemAccess,
    "network": NetworkAccess,
    "sensitivity": Sensitivity,
}
_BOOL_FIELDS = {
    "native_processes",
    "compiler",
    "shell",
    "agent_cli",
    "package_install",
}
_INT_FIELDS = {
    "max_duration_seconds",
    "max_memory_mb",
}
ALLOWED_TASK_FIELDS = (
    set(_ENUM_FIELDS) | _BOOL_FIELDS | _INT_FIELDS
)


class TaskValidationError(ValueError):
    """Agent-facing validation failure; message must stay structured."""


def load_task(path: Path) -> TaskRequirements:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as error:
        raise TaskValidationError(f"unreadable task file: {error}") from error

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise TaskValidationError(f"invalid JSON in task file: {error}") from error

    if not isinstance(data, dict):
        raise TaskValidationError("task file must be a JSON object")

    unknown = sorted(set(data) - ALLOWED_TASK_FIELDS)
    if unknown:
        raise TaskValidationError(f"unsupported_keys: {unknown}")

    kwargs: dict[str, object] = {}
    errors: list[str] = []

    for key, value in data.items():
        if key in _ENUM_FIELDS:
            enum_type = _ENUM_FIELDS[key]
            try:
                kwargs[key] = enum_type(value)
            except ValueError:
                allowed = [member.value for member in enum_type]
                errors.append(f"{key}: unknown value {value!r}; expected one of {allowed}")
        elif key in _BOOL_FIELDS:
            if isinstance(value, bool):
                kwargs[key] = value
            else:
                errors.append(f"{key}: expected boolean, got {type(value).__name__}")
        else:  # int fields
            if isinstance(value, int) and not isinstance(value, bool):
                kwargs[key] = value
            else:
                errors.append(f"{key}: expected integer, got {type(value).__name__}")

    if errors:
        raise TaskValidationError("; ".join(errors))

    return TaskRequirements(**kwargs)
