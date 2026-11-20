from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Mapping

REDACTED = "[REDACTED]"
GENESIS_HASH = "0" * 64

# Keys whose values are credentials whatever they contain.
_SECRET_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "private_key",
)


def _json_default(value: object) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)

    if isinstance(value, StrEnum):
        return value.value

    if isinstance(value, Path):
        return str(value)

    raise TypeError(f"cannot serialize {type(value).__name__}")


def _is_secret_key(key: object) -> bool:
    if not isinstance(key, str):
        return False
    lowered = key.lower()
    # Digests and counts are evidence, not credentials.
    if lowered.endswith(("_digest", "_hash", "_sha256", "_count")):
        return False
    return any(fragment in lowered for fragment in _SECRET_KEY_FRAGMENTS)


def canonical_event_bytes(event: Mapping[str, object]) -> bytes:
    """The exact bytes an event's hash covers: everything except ``hash``."""
    body = {key: value for key, value in event.items() if key != "hash"}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def event_hash(prev_hash: str, event: Mapping[str, object]) -> str:
    return hashlib.sha256(prev_hash.encode("ascii") + b"\n" + canonical_event_bytes(event)).hexdigest()


class EvidenceWriter:
    """Append-only session evidence.

    Secrets are redacted on structured values *before* serialization (so JSON
    escaping can never hide a secret from the scrubber), and again on the
    serialized text as a second line of defence.

    ``events.jsonl`` is a hash chain: every event carries ``prev_hash`` and
    ``hash = sha256(prev_hash + canonical(event))``. Every artifact written
    through this class is recorded as an event with its SHA-256, so the chain
    covers the whole evidence directory. Editing, reordering or removing any
    event breaks verification; truncating the tail is detectable against the
    head recorded elsewhere (``result.json`` / the control store).
    """

    def __init__(
        self,
        session_directory: Path,
        *,
        redact: tuple[str, ...] = (),
    ) -> None:
        self.session_directory = session_directory.expanduser().resolve()
        self.session_directory.mkdir(parents=True, exist_ok=True)

        self.events_path = self.session_directory / "events.jsonl"
        # Longest first so a secret containing another is scrubbed whole.
        self._redact_values = tuple(
            sorted({value for value in redact if value}, key=len, reverse=True)
        )
        self._sequence, self._head = self._resume()

    @property
    def head(self) -> str:
        """Hash of the newest event (the chain head)."""
        return self._head

    def _resume(self) -> tuple[int, str]:
        """Continue an existing chain instead of restarting it."""
        if not self.events_path.exists():
            return 0, GENESIS_HASH
        last: dict[str, object] | None = None
        with self.events_path.open(encoding="utf-8") as file:
            for line in file:
                if line.strip():
                    last = json.loads(line)
        if not last:
            return 0, GENESIS_HASH
        sequence = int(last.get("sequence", -1)) + 1
        head = last.get("hash")
        return sequence, head if isinstance(head, str) else GENESIS_HASH

    # MARK: redaction

    def _scrub_text(self, text: str) -> str:
        for value in self._redact_values:
            text = text.replace(value, REDACTED)
        return text

    def _scrub_value(self, value: object) -> object:
        """Redact secrets inside any structure, before it is serialized."""
        if is_dataclass(value) and not isinstance(value, type):
            value = asdict(value)
        if isinstance(value, Mapping):
            return {
                key: (REDACTED if _is_secret_key(key) and value[key] not in (None, "", [], {})
                      else self._scrub_value(value[key]))
                for key in value
            }
        if isinstance(value, (list, tuple)):
            return [self._scrub_value(item) for item in value]
        if isinstance(value, StrEnum):
            return value.value
        if isinstance(value, Path):
            return self._scrub_text(str(value))
        if isinstance(value, str):
            return self._scrub_text(value)
        return value

    # MARK: writing

    def record_event(
        self,
        kind: str,
        payload: Mapping[str, object] | None = None,
    ) -> None:
        event: dict[str, object] = {
            "sequence": self._sequence,
            "kind": kind,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "prev_hash": self._head,
        }
        if payload is not None:
            event["payload"] = self._scrub_value(dict(payload))
        # Round-trip through JSON so the hashed form is exactly what is stored.
        event = json.loads(json.dumps(event, default=_json_default))
        event["hash"] = event_hash(self._head, event)

        line = json.dumps(event, sort_keys=True, ensure_ascii=False)
        with self.events_path.open("a", encoding="utf-8") as file:
            file.write(line + "\n")

        self._head = event["hash"]
        self._sequence += 1

    def write_json(
        self,
        filename: str,
        value: object,
    ) -> Path:
        destination = self.session_directory / filename
        text = self._scrub_text(
            json.dumps(
                self._scrub_value(value),
                default=_json_default,
                indent=2,
                sort_keys=True,
            )
        ) + "\n"
        destination.write_text(text, encoding="utf-8")
        self._record_artifact(filename, text.encode("utf-8"))
        return destination

    def write_text_file(self, filename: str, text: str) -> Path:
        """Bounded text capture (stdout/stderr), scrubbed like all evidence."""
        destination = self.session_directory / filename
        bound = 100_000
        # Scrub before truncating so a secret cut at the boundary cannot leak.
        scrubbed = self._scrub_text(text)[:bound]
        destination.write_text(scrubbed, encoding="utf-8")
        self._record_artifact(filename, scrubbed.encode("utf-8"))
        return destination

    def _record_artifact(self, filename: str, data: bytes) -> None:
        self.record_event(
            "artifact_written",
            {"file": filename, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)},
        )


def verify_evidence(session_directory: Path) -> dict[str, object]:
    """Check the hash chain and every recorded artifact.

    Returns ``{"valid": bool, "events": n, "head": str, "problems": [...]}``.
    For each file the *latest* recorded digest must match what is on disk.
    """
    directory = session_directory.expanduser().resolve()
    events_path = directory / "events.jsonl"
    problems: list[str] = []
    if not events_path.exists():
        return {"valid": False, "events": 0, "head": None, "problems": ["events.jsonl is missing"]}

    prev = GENESIS_HASH
    count = 0
    artifacts: dict[str, str] = {}
    chained = False
    with events_path.open(encoding="utf-8") as file:
        for number, line in enumerate(file, start=1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except ValueError:
                problems.append(f"line {number}: not JSON")
                break
            if "hash" not in event:
                # Written before hash chaining existed; cannot be verified.
                problems.append(f"line {number}: event is not hash-chained")
                break
            chained = True
            if event.get("sequence") != count:
                problems.append(f"line {number}: sequence {event.get('sequence')} != {count}")
            if event.get("prev_hash") != prev:
                problems.append(f"line {number}: prev_hash does not link to the previous event")
            expected = event_hash(event.get("prev_hash", ""), event)
            if event["hash"] != expected:
                problems.append(f"line {number}: event content does not match its hash")
            prev = event["hash"]
            count += 1
            payload = event.get("payload") or {}
            if event.get("kind") == "artifact_written" and isinstance(payload, dict):
                artifacts[str(payload.get("file"))] = str(payload.get("sha256"))

    for name, digest in sorted(artifacts.items()):
        path = directory / name
        if not path.exists():
            problems.append(f"{name}: recorded but missing")
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            problems.append(f"{name}: modified after it was recorded")

    return {
        "valid": chained and not problems,
        "events": count,
        "head": prev if count else None,
        "artifacts": len(artifacts),
        "problems": problems,
    }
