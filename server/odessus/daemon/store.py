"""Event log, projections, command receipts, and effect outbox in one SQLite file.

Every state change is committed as one transaction holding the new events,
the projection documents they produce, the command receipt, and any effects
to run afterwards. Events get a store-assigned, strictly increasing
``sequence``; clients read a snapshot at sequence N and then apply events
with sequence > N, so they never miss or double-apply a change.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping


SCHEMA_VERSION = 1


@dataclass(frozen=True, slots=True)
class NewEvent:
    event_id: str
    type: str
    aggregate_kind: str
    aggregate_id: str
    payload: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class StoredEvent:
    sequence: int
    event_id: str
    type: str
    aggregate_kind: str
    aggregate_id: str
    command_id: str | None
    occurred_at: str
    payload: Mapping[str, object]

    def to_document(self) -> dict[str, object]:
        return {
            "sequence": self.sequence,
            "event_id": self.event_id,
            "type": self.type,
            "aggregate": {"kind": self.aggregate_kind, "id": self.aggregate_id},
            "command_id": self.command_id,
            "occurred_at": self.occurred_at,
            "payload": dict(self.payload),
        }


@dataclass(frozen=True, slots=True)
class NewEffect:
    effect_id: str
    kind: str
    payload: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Effect:
    effect_id: str
    kind: str
    payload: Mapping[str, object]
    status: str
    attempts: int
    last_error: str | None
    causation_sequence: int | None


@dataclass(frozen=True, slots=True)
class Receipt:
    command_id: str
    method: str
    result: Mapping[str, object]
    last_sequence: int


@dataclass(frozen=True, slots=True)
class Snapshot:
    sequence: int
    projections: Mapping[str, Mapping[str, Mapping[str, object]]]

    def to_document(self) -> dict[str, object]:
        return {
            "snapshot_sequence": self.sequence,
            "projections": {kind: dict(docs) for kind, docs in self.projections.items()},
        }


class ControlStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._create_schema()
        try:
            path.chmod(0o600)
        except OSError:
            pass

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _create_schema(self) -> None:
        with self._lock:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    type TEXT NOT NULL,
                    aggregate_kind TEXT NOT NULL,
                    aggregate_id TEXT NOT NULL,
                    command_id TEXT,
                    occurred_at TEXT NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_aggregate ON events(aggregate_kind, aggregate_id);
                CREATE TABLE IF NOT EXISTS receipts (
                    command_id TEXT PRIMARY KEY,
                    method TEXT NOT NULL,
                    result TEXT NOT NULL,
                    last_sequence INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS projections (
                    kind TEXT NOT NULL,
                    id TEXT NOT NULL,
                    document TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    PRIMARY KEY (kind, id)
                );
                CREATE TABLE IF NOT EXISTS outbox (
                    effect_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'completed', 'failed', 'retired')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    causation_sequence INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS outbox_status ON outbox(status, created_at);
                """
            )
            self._db.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )

    # --- writes ---------------------------------------------------------

    def commit(
        self,
        *,
        command_id: str | None,
        method: str | None,
        occurred_at: str,
        events: Iterable[NewEvent],
        projections: Iterable[tuple[str, str, Mapping[str, object]]],
        effects: Iterable[NewEffect],
        result: Mapping[str, object],
    ) -> tuple[Receipt | None, list[StoredEvent]]:
        """Append events, projections, effects, and the receipt atomically."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                stored: list[StoredEvent] = []
                for event in events:
                    cursor = self._db.execute(
                        "INSERT INTO events(event_id, type, aggregate_kind, aggregate_id, command_id, occurred_at, payload) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            event.event_id,
                            event.type,
                            event.aggregate_kind,
                            event.aggregate_id,
                            command_id,
                            occurred_at,
                            json.dumps(dict(event.payload), sort_keys=True),
                        ),
                    )
                    stored.append(
                        StoredEvent(
                            cursor.lastrowid,
                            event.event_id,
                            event.type,
                            event.aggregate_kind,
                            event.aggregate_id,
                            command_id,
                            occurred_at,
                            dict(event.payload),
                        )
                    )
                last_sequence = stored[-1].sequence if stored else self._last_sequence()
                for kind, identifier, document in projections:
                    self._db.execute(
                        "INSERT OR REPLACE INTO projections(kind, id, document, sequence) VALUES (?, ?, ?, ?)",
                        (kind, identifier, json.dumps(dict(document), sort_keys=True), last_sequence),
                    )
                for effect in effects:
                    self._db.execute(
                        "INSERT INTO outbox(effect_id, kind, payload, status, causation_sequence, created_at, updated_at) "
                        "VALUES (?, ?, ?, 'pending', ?, ?, ?)",
                        (
                            effect.effect_id,
                            effect.kind,
                            json.dumps(dict(effect.payload), sort_keys=True),
                            last_sequence,
                            occurred_at,
                            occurred_at,
                        ),
                    )
                receipt = None
                if command_id is not None:
                    receipt = Receipt(command_id, method or "", dict(result), last_sequence)
                    self._db.execute(
                        "INSERT INTO receipts(command_id, method, result, last_sequence) VALUES (?, ?, ?, ?)",
                        (command_id, method or "", json.dumps(dict(result), sort_keys=True), last_sequence),
                    )
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            return receipt, stored

    # --- reads ----------------------------------------------------------

    def _last_sequence(self) -> int:
        row = self._db.execute("SELECT COALESCE(MAX(sequence), 0) FROM events").fetchone()
        return int(row[0])

    def last_sequence(self) -> int:
        with self._lock:
            return self._last_sequence()

    def receipt(self, command_id: str) -> Receipt | None:
        with self._lock:
            row = self._db.execute(
                "SELECT command_id, method, result, last_sequence FROM receipts WHERE command_id = ?",
                (command_id,),
            ).fetchone()
        if row is None:
            return None
        return Receipt(row[0], row[1], json.loads(row[2]), row[3])

    def projection(self, kind: str, identifier: str) -> dict[str, object] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT document FROM projections WHERE kind = ? AND id = ?", (kind, identifier)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def projections(self, kind: str) -> list[dict[str, object]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT document FROM projections WHERE kind = ? ORDER BY id", (kind,)
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def snapshot(self) -> Snapshot:
        """All projections and the sequence they reflect, read consistently."""
        with self._lock:
            sequence = self._last_sequence()
            documents: dict[str, dict[str, Mapping[str, object]]] = {}
            for kind, identifier, document in self._db.execute(
                "SELECT kind, id, document FROM projections ORDER BY kind, id"
            ):
                documents.setdefault(kind, {})[identifier] = json.loads(document)
        return Snapshot(sequence, documents)

    def events_after(self, sequence: int, *, limit: int = 500) -> list[StoredEvent]:
        with self._lock:
            rows = self._db.execute(
                "SELECT sequence, event_id, type, aggregate_kind, aggregate_id, command_id, occurred_at, payload "
                "FROM events WHERE sequence > ? ORDER BY sequence LIMIT ?",
                (sequence, limit),
            ).fetchall()
        return [StoredEvent(*row[:7], json.loads(row[7])) for row in rows]

    # --- outbox ---------------------------------------------------------

    def claim_effect(self, now: str, *, kinds: Iterable[str] | None = None) -> Effect | None:
        """Mark the oldest pending effect (optionally of the given kinds) running."""
        with self._lock:
            wanted = tuple(kinds) if kinds is not None else None
            if wanted is not None and not wanted:
                return None
            filter_sql = f" AND kind IN ({','.join('?' * len(wanted))})" if wanted else ""
            row = self._db.execute(
                "SELECT effect_id FROM outbox WHERE status = 'pending'" + filter_sql
                + " ORDER BY created_at, rowid LIMIT 1",
                wanted or (),
            ).fetchone()
            if row is None:
                return None
            self._db.execute(
                "UPDATE outbox SET status = 'running', attempts = attempts + 1, updated_at = ? WHERE effect_id = ?",
                (now, row[0]),
            )
            return self.effect(row[0])

    def claim_effect_by_id(self, effect_id: str, now: str) -> Effect | None:
        """Mark one specific effect running, only if it is still pending."""
        with self._lock:
            cursor = self._db.execute(
                "UPDATE outbox SET status = 'running', attempts = attempts + 1, updated_at = ? "
                "WHERE effect_id = ? AND status = 'pending'",
                (now, effect_id),
            )
            if cursor.rowcount != 1:
                return None
            return self.effect(effect_id)

    def effect(self, effect_id: str) -> Effect | None:
        with self._lock:
            row = self._db.execute(
                "SELECT effect_id, kind, payload, status, attempts, last_error, causation_sequence "
                "FROM outbox WHERE effect_id = ?",
                (effect_id,),
            ).fetchone()
        if row is None:
            return None
        return Effect(row[0], row[1], json.loads(row[2]), row[3], row[4], row[5], row[6])

    def effects(self, status: str | None = None) -> list[Effect]:
        with self._lock:
            query = "SELECT effect_id FROM outbox" + (" WHERE status = ?" if status else "") + " ORDER BY created_at, rowid"
            ids = [row[0] for row in self._db.execute(query, (status,) if status else ())]
        return [effect for effect in (self.effect(i) for i in ids) if effect is not None]

    def finish_effect(self, effect_id: str, *, status: str, now: str, error: str | None = None) -> None:
        if status not in {"completed", "failed", "retired", "pending"}:
            raise ValueError(f"invalid effect status: {status}")
        with self._lock:
            self._db.execute(
                "UPDATE outbox SET status = ?, last_error = ?, updated_at = ? WHERE effect_id = ?",
                (status, error, now, effect_id),
            )
