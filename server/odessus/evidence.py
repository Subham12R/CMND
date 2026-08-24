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
    def __init__(
        self,
        session_directory: Path,
        *,
        redact: tuple[str, ...] = (),
    ) -> None:
        self.session_directory = session_directory.expanduser().resolve()
        self.session_directory.mkdir(parents=True, exist_ok=True)

        self.events_path = self.session_directory / "events.jsonl"
        # Secret values never touch disk: every write passes the scrubber.
        self._redact_values = tuple(value for value in redact if value)
        self._sequence = 0

    def _scrub_text(self, text: str) -> str:
        for value in self._redact_values:
            text = text.replace(value, "[REDACTED]")
        return text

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
            file.write(self._scrub_text(json.dumps(
                event,
                default=_json_default,
                sort_keys=True,
            )) + "\n")

        self._sequence += 1

    def write_json(
        self,
        filename: str,
        value: object,
    ) -> Path:
        destination = self.session_directory / filename

        with destination.open("w", encoding="utf-8") as file:
            file.write(
                self._scrub_text(
                    json.dumps(
                        value,
                        default=_json_default,
                        indent=2,
                        sort_keys=True,
                    )
                )
            )
            file.write("\n")

        return destination

    def write_text_file(self, filename: str, text: str) -> Path:
        """Bounded text capture (stdout/stderr), scrubbed like all evidence."""
        destination = self.session_directory / filename
        bound = 100_000
        destination.write_text(
            self._scrub_text(text[:bound]),
            encoding="utf-8",
        )
        return destination
