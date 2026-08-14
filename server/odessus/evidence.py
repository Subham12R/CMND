from __future__ import annotations
from dataclasses import asdict, is_dataclass

import json
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping


def _json_default(value: object) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)


    if isinstance(value, StrEnum):
        return value.value

    if isinstance(value, Path):
        return str(value)

    raise TypeError(f"cannot serialize {type(value).__name__}")


class EvidenceWriter:
    def __init__(self, session_directory: Path) -> None:
        self.session_directory = session_directory.expanduser().resolve()
        self.session_directory.mkdir(parents=True, exist_ok=True)

        self.events_path = self.session_directory / "events.jsonl"
        self._sequence = 0

    def record_event(
        self,
        kind: str,
        payload: Mapping[str, object] | None = None,
    ) -> None:
        event: dict[str, object] = {
            "sequence": self._sequence,
            "kind": kind,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        if payload is not None:
            event["payload"] = dict(payload)

        with self.events_path.open("a", encoding="utf-8") as file:
            file.write(
                json.dumps(
                    event,
                    default=_json_default,
                    sort_keys=True,
                )
                + "\n"
            )

        self._sequence += 1

    def write_json(
        self,
        filename: str,
        value: object,
    ) -> Path:
        destination = self.session_directory / filename

        with destination.open("w", encoding="utf-8") as file:
            json.dump(
                value,
                file,
                default=_json_default,
                indent=2,
                sort_keys=True,
            )
            file.write("\n")

        return destination
