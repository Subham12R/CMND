"""Interactive agent CLIs under a real pseudo-terminal.

The control plane owns the PTY so policy, the trusted-host acknowledgement and
evidence still apply when the operator drives an agent's own terminal UI. Raw
terminal bytes are buffered with absolute offsets for clients to page through.
Input is written through and only counted; it is not logged separately. The
screen transcript is evidence, so anything the terminal echoes (normal typing)
appears in it, while no-echo prompts (passwords) do not.
"""

from __future__ import annotations

import errno
import fcntl
import os
import pty
import re
import signal
import struct
import termios
import threading
import time
import warnings
from pathlib import Path
from typing import Mapping, Sequence

from odessus.host_process import HostProcessOutput, HostProcessResult, _BoundedOutput

MAX_TERMINAL_BUFFER_BYTES = 4 * 1024 * 1024
MAX_TERMINAL_WRITE_BYTES = 8 * 1024

_ANSI_ESCAPE_RE = re.compile(r"\x1b(?:\[[0-9;?]*[A-Za-z]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[()][0-9A-Za-z])")
_PERMISSION_PROMPT_RE = re.compile(
    r"(?:"
    r"\[y/n\]|\[Y/n\]|\[y/N\]|\(y/n\)|\(Y/n\)|\(y/N\)"
    r"|allow\s+(?:once|always|this|tool|command|execution|edit|bash|write)"
    r"|do\s+you\s+want\s+to\s+(?:proceed|allow|run|execute|continue|apply)"
    r"|permission\s+(?:required|requested|needed)"
    r"|approve\s+(?:this|command|tool|action|execution)"
    r"|requires?\s+(?:your\s+)?(?:approval|confirmation|permission)"
    r"|waiting\s+for\s+(?:your\s+)?(?:approval|permission|confirmation)"
    r"|press\s+enter\s+to\s+(?:confirm|approve|allow)"
    r"|yes,\s+allow"
    r")",
    re.IGNORECASE,
)


def _set_size(fd: int, cols: int, rows: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


class PtyHostProcess:
    def __init__(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        cols: int = 120,
        rows: int = 32,
        termination_grace_seconds: float = 3.0,
    ) -> None:
        if not argv or not os.path.isabs(argv[0]):
            raise ValueError("terminal executable must be an absolute path")
        if not 20 <= cols <= 500 or not 5 <= rows <= 300:
            raise ValueError("terminal size is out of range")
        child_env = dict(env)
        child_env.setdefault("TERM", "xterm-256color")
        child_env.setdefault("COLORTERM", "truecolor")

        # pty.fork gives the child a controlling terminal (so ^C, job control
        # and window-size signals behave); the child only chdirs and execs.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = pty.fork()
        if pid == 0:  # pragma: no cover - runs in the child
            try:
                os.chdir(cwd)
                os.execve(argv[0], list(argv), child_env)
            finally:
                os._exit(127)

        self._pid = pid
        self._fd = fd
        _set_size(fd, cols, rows)
        self._grace = termination_grace_seconds
        self._output = _BoundedOutput(MAX_TERMINAL_BUFFER_BYTES)
        self._input_bytes = 0
        self._last_output_at = 0.0
        self._last_input_at = 0.0
        self._recent_tail = ""
        self._tail_lock = threading.Lock()
        self._exit_code: int | None = None
        self._exited = threading.Event()
        self._cancel_requested = threading.Event()
        self._write_lock = threading.Lock()
        self._result: HostProcessResult | None = None
        self._result_lock = threading.Lock()
        self._reader = threading.Thread(target=self._read_loop, name=f"pty-read-{pid}", daemon=True)
        self._waiter = threading.Thread(target=self._wait_loop, name=f"pty-wait-{pid}", daemon=True)
        self._reader.start()
        self._waiter.start()

    # MARK: interface shared with RunningHostProcess

    @property
    def process_id(self) -> int:
        return self._pid

    @property
    def input_bytes(self) -> int:
        return self._input_bytes

    @property
    def exited(self) -> bool:
        return self._exited.is_set()

    @property
    def exit_code(self) -> int | None:
        return self._exit_code

    def activity(self, *, quiet_seconds: float = 1.5) -> str:
        """herdr-style status from what the screen is doing: working/needs_permission/idle/done."""
        if self._exited.is_set():
            return "done"
        if self._last_output_at and time.monotonic() - self._last_output_at < quiet_seconds:
            return "working"
        if self.needs_permission():
            return "needs_permission"
        return "idle"

    def needs_permission(self) -> bool:
        """True when the terminal is waiting on an interactive permission/approval prompt."""
        if self._exited.is_set():
            return False
        if self._last_input_at >= self._last_output_at and self._last_input_at > 0:
            return False
        with self._tail_lock:
            tail = self._recent_tail
        if not tail:
            return False
        cleaned = _ANSI_ESCAPE_RE.sub("", tail)
        last_lines = "\n".join(cleaned.splitlines()[-10:])
        return bool(_PERMISSION_PROMPT_RE.search(last_lines))

    def read_output(self, *, stdout_offset: int, stderr_offset: int, max_bytes: int) -> HostProcessOutput:
        if stdout_offset < 0 or stderr_offset < 0 or max_bytes <= 0:
            raise ValueError("invalid terminal read")
        return self._output.page(stdout_offset=stdout_offset, stderr_offset=stderr_offset, max_bytes=max_bytes)

    def cancel(self) -> bool:
        if self._exited.is_set():
            return False
        self._cancel_requested.set()
        self._terminate()
        return True

    def wait(self, *, timeout_seconds: float) -> HostProcessResult:
        with self._result_lock:
            if self._result is not None:
                return self._result
            status, reason = "completed", None
            if not self._exited.wait(timeout_seconds):
                self._terminate()
                self._exited.wait(self._grace + 1)
                status, reason = "timed_out", f"terminal session timed out after {timeout_seconds:g}s"
            elif self._cancel_requested.is_set():
                status, reason = "cancelled", "process cancelled"
            elif self._exit_code not in (0, None):
                status, reason = "failed", f"process exited {self._exit_code}"
            self._reader.join(timeout=1.0)
            transcript, _, truncated, base, _ = self._output.all()
            self._result = HostProcessResult(
                status=status,
                process_id=self._pid,
                exit_code=self._exit_code,
                stdout=transcript.decode("utf-8", errors="replace"),
                stderr="",
                output_truncated=truncated,
                reason=reason,
                stdout_base=base,
            )
            return self._result

    # MARK: terminal I/O

    def write(self, data: bytes) -> int:
        if len(data) > MAX_TERMINAL_WRITE_BYTES:
            raise ValueError("terminal input chunk is too large")
        if self._exited.is_set():
            raise ValueError("terminal session has ended")
        with self._write_lock:
            view = memoryview(data)
            while view:
                written = os.write(self._fd, view)
                view = view[written:]
            self._input_bytes += len(data)
            self._last_input_at = time.monotonic()
        with self._tail_lock:
            self._recent_tail = ""
        return len(data)

    def resize(self, cols: int, rows: int) -> None:
        if not 20 <= cols <= 500 or not 5 <= rows <= 300:
            raise ValueError("terminal size is out of range")
        if self._exited.is_set():
            return
        _set_size(self._fd, cols, rows)
        try:
            os.killpg(self._pid, signal.SIGWINCH)
        except ProcessLookupError:
            pass

    # MARK: internals

    def _read_loop(self) -> None:
        while True:
            try:
                chunk = os.read(self._fd, 16384)
            except OSError as error:
                if error.errno == errno.EINTR:
                    continue
                break  # EIO once the child side closes
            if not chunk:
                break
            self._output.append("stdout", chunk)
            self._last_output_at = time.monotonic()
            decoded = chunk.decode("utf-8", errors="ignore")
            if decoded:
                with self._tail_lock:
                    self._recent_tail = (self._recent_tail + decoded)[-2048:]

    def _wait_loop(self) -> None:
        try:
            _, status = os.waitpid(self._pid, 0)
            self._exit_code = os.waitstatus_to_exitcode(status)
        except ChildProcessError:
            self._exit_code = None
        finally:
            self._exited.set()
            # Let the reader drain what the child wrote last, then release the PTY.
            self._reader.join(timeout=1.0)
            try:
                os.close(self._fd)
            except OSError:
                pass

    def _terminate(self) -> None:
        for sig in (signal.SIGHUP, signal.SIGTERM):
            try:
                os.killpg(self._pid, sig)
            except ProcessLookupError:
                return
            if self._exited.wait(self._grace / 2):
                return
        try:
            os.killpg(self._pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        deadline = time.monotonic() + self._grace
        while not self._exited.is_set() and time.monotonic() < deadline:
            self._exited.wait(0.05)
