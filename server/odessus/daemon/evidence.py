"""Incremental run evidence: output is kept as it arrives, not when the turn ends.

Every chunk a turn prints is appended to ``runs/<run_id>/stdout.log`` or
``stderr.log`` (0600) straight away, so a crash loses nothing already
printed. A flusher thread also reports the output as ``run.output`` events in
batches, so clients see it live:

- events carry whole lines where possible (a partial line is sent once it
  has waited ``partial_after`` seconds or grown past ``flush_bytes``), so
  token-shaped secrets are redacted on whole lines;
- each event names its byte ``offset`` and ``length`` in the log file;
- once a run's events have carried ``event_budget`` bytes, one last event
  says so and the rest stays only in the log file, which is itself capped at
  ``file_cap`` bytes per stream.
"""

from __future__ import annotations

import codecs
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable, Literal


Stream = Literal["stdout", "stderr"]
OutputReport = Callable[[Stream, int, int, str, bool], None]  # stream, offset, length, text, truncated

DEFAULT_FLUSH_INTERVAL = 0.25
DEFAULT_FLUSH_BYTES = 16 * 1024
DEFAULT_PARTIAL_AFTER = 1.0
DEFAULT_EVENT_BUDGET = 1_000_000
DEFAULT_FILE_CAP = 64 * 1024 * 1024
REDACTED = "[redacted]"

SECRET_SHAPES = re.compile(
    r"sk-ant-[A-Za-z0-9_-]{8,}"
    r"|sk-(?:proj-)?[A-Za-z0-9_-]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)


def redact(text: str) -> str:
    return SECRET_SHAPES.sub(REDACTED, text)


class _StreamState:
    def __init__(self, path: Path, file_cap: int) -> None:
        self.descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        os.fchmod(self.descriptor, 0o600)
        self.file_cap = file_cap
        self.written = 0  # bytes in the log file
        self.reported = 0  # bytes already covered by events
        self.pending = bytearray()
        self.pending_since: float | None = None
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")


class RunEvidence:
    def __init__(
        self,
        run_directory: Path,
        report: OutputReport | None = None,
        *,
        flush_interval: float = DEFAULT_FLUSH_INTERVAL,
        flush_bytes: int = DEFAULT_FLUSH_BYTES,
        partial_after: float = DEFAULT_PARTIAL_AFTER,
        event_budget: int = DEFAULT_EVENT_BUDGET,
        file_cap: int = DEFAULT_FILE_CAP,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        run_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._report = report
        self._flush_bytes = flush_bytes
        self._partial_after = partial_after
        self._event_budget = event_budget
        self._clock = clock
        self._streams: dict[Stream, _StreamState] = {
            "stdout": _StreamState(run_directory / "stdout.log", file_cap),
            "stderr": _StreamState(run_directory / "stderr.log", file_cap),
        }
        self._event_bytes = 0
        self._budget_spent = False
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._flusher = None
        if report is not None:
            self._flusher = threading.Thread(
                target=self._flush_forever, args=(flush_interval,), name="odessus-evidence", daemon=True
            )
            self._flusher.start()

    @property
    def file_truncated(self) -> bool:
        return any(state.written >= state.file_cap for state in self._streams.values())

    def write(self, stream: Stream, chunk: bytes) -> None:
        """Called from the output drain threads with each chunk as it arrives."""
        if not chunk or self._closed.is_set():
            return
        with self._lock:
            state = self._streams[stream]
            kept = chunk[: max(0, state.file_cap - state.written)]
            if kept:
                os.write(state.descriptor, kept)
                state.written += len(kept)
                if self._report is not None and not self._budget_spent:
                    if state.pending_since is None:
                        state.pending_since = self._clock()
                    state.pending.extend(kept)
                    if len(state.pending) >= self._flush_bytes:
                        self._emit(stream, state, whole_lines_only=False)

    def close(self) -> None:
        """Report everything still pending, then close the log files."""
        if self._closed.is_set():
            return
        self._closed.set()
        if self._flusher is not None:
            self._flusher.join(timeout=5)
        with self._lock:
            for stream, state in self._streams.items():
                if self._report is not None and state.pending and not self._budget_spent:
                    self._emit(stream, state, whole_lines_only=False, final=True)
                os.close(state.descriptor)

    def _flush_forever(self, interval: float) -> None:
        while not self._closed.wait(interval):
            with self._lock:
                for stream, state in self._streams.items():
                    if state.pending and not self._budget_spent:
                        stale = self._clock() - (state.pending_since or 0.0) >= self._partial_after
                        self._emit(stream, state, whole_lines_only=not stale)

    def _emit(self, stream: Stream, state: _StreamState, *, whole_lines_only: bool, final: bool = False) -> None:
        # Called with the lock held. Reporting under the lock keeps each
        # stream's events in offset order.
        end = len(state.pending)
        if whole_lines_only:
            end = state.pending.rfind(b"\n") + 1
            if end == 0:
                return
        piece = bytes(state.pending[:end])
        del state.pending[:end]
        state.pending_since = self._clock() if state.pending else None
        text = redact(state.decoder.decode(piece, final=final))
        offset = state.reported
        state.reported += len(piece)
        truncated = self._event_bytes + len(piece) > self._event_budget
        if truncated:
            self._budget_spent = True
            text = ""
            for other in self._streams.values():
                other.pending.clear()
        self._event_bytes += len(piece)
        assert self._report is not None
        self._report(stream, offset, len(piece), text, truncated)
