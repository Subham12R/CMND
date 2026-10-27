from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Literal, Mapping, Sequence


OutputSink = Callable[[Literal["stdout", "stderr"], bytes], None]


@dataclass(frozen=True, slots=True)
class HostProcessResult:
    status: str  # completed | failed | timed_out | cancelled
    process_id: int | None
    exit_code: int | None
    stdout: str
    stderr: str
    output_truncated: bool
    reason: str | None = None
    stdout_base: int = 0
    stderr_base: int = 0


@dataclass(frozen=True, slots=True)
class HostProcessOutput:
    """A bounded incremental snapshot of the child process output."""

    stdout: bytes
    stderr: bytes
    stdout_cursor: int
    stderr_cursor: int
    output_truncated: bool
    stdout_base: int = 0
    stderr_base: int = 0


class _BoundedOutput:
    def __init__(self, max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._stdout = bytearray()
        self._stderr = bytearray()
        self._stdout_base = 0
        self._stderr_base = 0
        self._retained_bytes = 0
        self._chunks: deque[tuple[Literal["stdout", "stderr"], int]] = deque()
        self._truncated = False
        self._lock = threading.Lock()

    def append(self, stream: Literal["stdout", "stderr"], chunk: bytes) -> None:
        if not chunk:
            return
        with self._lock:
            retained = chunk
            if len(retained) > self._max_bytes:
                retained = retained[-self._max_bytes :]
                if stream == "stdout":
                    self._stdout_base += len(chunk) - len(retained)
                else:
                    self._stderr_base += len(chunk) - len(retained)
                self._truncated = True
            target = self._stdout if stream == "stdout" else self._stderr
            target.extend(retained)
            self._chunks.append((stream, len(retained)))
            self._retained_bytes += len(retained)
            self._evict_oldest()
            if len(retained) < len(chunk):
                self._truncated = True

    def page(
        self,
        *,
        stdout_offset: int,
        stderr_offset: int,
        max_bytes: int,
    ) -> HostProcessOutput:
        with self._lock:
            stdout, stdout_cursor = self._stream_page(
                self._stdout,
                self._stdout_base,
                stdout_offset,
                max_bytes,
            )
            remaining = max_bytes - len(stdout)
            stderr, stderr_cursor = self._stream_page(
                self._stderr,
                self._stderr_base,
                stderr_offset,
                remaining,
            )
            return HostProcessOutput(
                stdout=stdout,
                stderr=stderr,
                stdout_cursor=stdout_cursor,
                stderr_cursor=stderr_cursor,
                output_truncated=self._truncated,
                stdout_base=self._stdout_base,
                stderr_base=self._stderr_base,
            )

    def _stream_page(
        self,
        data: bytearray,
        base: int,
        offset: int,
        limit: int,
    ) -> tuple[bytes, int]:
        start = max(offset, base)
        end = min(start + limit, base + len(data))
        start_index = start - base
        end_index = end - base
        return bytes(data[start_index:end_index]), end

    def _evict_oldest(self) -> None:
        excess = self._retained_bytes - self._max_bytes
        if excess > 0:
            self._truncated = True
        while excess > 0 and self._chunks:
            stream, length = self._chunks[0]
            removed = min(length, excess)
            target = self._stdout if stream == "stdout" else self._stderr
            del target[:removed]
            if stream == "stdout":
                self._stdout_base += removed
            else:
                self._stderr_base += removed
            self._retained_bytes -= removed
            excess -= removed
            if removed == length:
                self._chunks.popleft()
            else:
                self._chunks[0] = (stream, length - removed)

    def all(self) -> tuple[bytes, bytes, bool, int, int]:
        with self._lock:
            return (
                bytes(self._stdout),
                bytes(self._stderr),
                self._truncated,
                self._stdout_base,
                self._stderr_base,
            )


class RunningHostProcess:
    """One argv-only child process group owned by a supervisor."""

    def __init__(
        self,
        *,
        process: subprocess.Popen[bytes],
        stdout_pipe: BinaryIO,
        stderr_pipe: BinaryIO,
        output: _BoundedOutput,
        supervisor: HostProcessSupervisor,
        on_output: OutputSink | None = None,
    ) -> None:
        self._process = process
        self._on_output = on_output
        self._stdout_pipe = stdout_pipe
        self._stderr_pipe = stderr_pipe
        self._output = output
        self._supervisor = supervisor
        self._stdout_thread = threading.Thread(
            target=self._drain_output,
            args=(stdout_pipe, "stdout"),
            name=f"odessus-stdout-{process.pid}",
            daemon=True,
        )
        self._stderr_thread = threading.Thread(
            target=self._drain_output,
            args=(stderr_pipe, "stderr"),
            name=f"odessus-stderr-{process.pid}",
            daemon=True,
        )
        self._cancel_requested = threading.Event()
        self._termination_lock = threading.Lock()
        self._wait_lock = threading.Lock()
        self._result: HostProcessResult | None = None
        self._stdout_thread.start()
        self._stderr_thread.start()

    @property
    def process_id(self) -> int:
        return self._process.pid

    def wait(self, *, timeout_seconds: float) -> HostProcessResult:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        with self._wait_lock:
            if self._result is not None:
                return self._result
            self._result = self._wait_once(timeout_seconds)
            return self._result

    def read_output(
        self,
        *,
        stdout_offset: int,
        stderr_offset: int,
        max_bytes: int,
    ) -> HostProcessOutput:
        if stdout_offset < 0 or stderr_offset < 0:
            raise ValueError("output cursors must be non-negative")
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        return self._output.page(
            stdout_offset=stdout_offset,
            stderr_offset=stderr_offset,
            max_bytes=max_bytes,
        )

    def cancel(self) -> bool:
        with self._termination_lock:
            if self._process.poll() is not None:
                return False
            self._cancel_requested.set()
            self._supervisor._terminate_group(self._process)
            return True

    def pause(self) -> bool:
        return self._signal_group(signal.SIGSTOP)

    def resume(self) -> bool:
        return self._signal_group(signal.SIGCONT)

    def _wait_once(self, timeout_seconds: float) -> HostProcessResult:
        deadline = time.monotonic() + timeout_seconds
        status = "completed"
        reason: str | None = None
        exit_code: int | None = None

        while True:
            if self._cancel_requested.is_set():
                self._terminate_group()
                status = "cancelled"
                reason = "process cancelled"
                break

            exit_code = self._process.poll()
            if exit_code is not None:
                status = "completed" if exit_code == 0 else "failed"
                if exit_code != 0:
                    reason = f"process exited {exit_code}"
                break

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._terminate_group()
                status = "timed_out"
                reason = f"process timed out after {timeout_seconds:g}s"
                exit_code = None
                break
            self._cancel_requested.wait(min(0.05, remaining))

        self._join_output_threads()
        (
            stdout_bytes,
            stderr_bytes,
            truncated,
            stdout_base,
            stderr_base,
        ) = self._output.all()
        return HostProcessResult(
            status=status,
            process_id=self.process_id,
            exit_code=exit_code,
            stdout=stdout_bytes.decode("utf-8", errors="replace"),
            stderr=stderr_bytes.decode("utf-8", errors="replace"),
            output_truncated=truncated,
            reason=reason,
            stdout_base=stdout_base,
            stderr_base=stderr_base,
        )

    def _drain_output(
        self,
        stream: BinaryIO,
        channel: Literal["stdout", "stderr"],
    ) -> None:
        try:
            while True:
                chunk = os.read(stream.fileno(), 8192)
                if not chunk:
                    return
                self._output.append(channel, chunk)
                if self._on_output is not None:
                    self._on_output(channel, chunk)
        except (OSError, ValueError):
            return
        finally:
            try:
                stream.close()
            except OSError:
                pass

    def _join_output_threads(self) -> None:
        timeout = max(1.0, self._supervisor.termination_grace_seconds)
        self._stdout_thread.join(timeout=timeout)
        self._stderr_thread.join(timeout=timeout)
        # A descendant that survives the process-group cleanup may retain a
        # pipe. Do not let that untracked descendant hold the control plane.
        for stream in (self._stdout_pipe, self._stderr_pipe):
            try:
                stream.close()
            except OSError:
                pass

    def _terminate_group(self) -> None:
        with self._termination_lock:
            if self._process.poll() is not None:
                return
            self._supervisor._terminate_group(self._process)

    def _signal_group(self, signal_number: signal.Signals) -> bool:
        if self._process.poll() is not None:
            return False
        try:
            os.killpg(self.process_id, signal_number)
        except ProcessLookupError:
            return False
        return True


def _feed_stdin(pipe: BinaryIO, data: bytes) -> None:
    try:
        pipe.write(data)
        pipe.flush()
    except (BrokenPipeError, OSError, ValueError):
        pass  # the child exited or closed stdin early; its exit status says why
    finally:
        try:
            pipe.close()
        except (BrokenPipeError, OSError):
            pass


class HostProcessSupervisor:
    """Runs argv-only host children in owned process groups with hard bounds."""

    def __init__(
        self,
        *,
        max_output_bytes: int = 100_000,
        termination_grace_seconds: float = 1.0,
    ) -> None:
        if max_output_bytes <= 0:
            raise ValueError("max_output_bytes must be positive")
        if termination_grace_seconds <= 0:
            raise ValueError("termination_grace_seconds must be positive")
        self.max_output_bytes = max_output_bytes
        self.termination_grace_seconds = termination_grace_seconds

    def start(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        inherit_environment: bool = True,
        stdin: bytes | None = None,
        on_output: OutputSink | None = None,
    ) -> RunningHostProcess:
        """Start ``argv`` in its own process group.

        ``inherit_environment=False`` gives the child exactly ``env`` and
        nothing else. ``stdin`` bytes are written from a thread and the pipe
        is then closed, so a prompt larger than the pipe buffer can't block.
        ``on_output`` receives each chunk from the drain threads as it arrives.
        """
        self._validate_start(argv, cwd)
        child_env = os.environ.copy() if inherit_environment else {}
        if env is not None:
            child_env.update(env)

        process = subprocess.Popen(
            list(argv),
            cwd=cwd,
            stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env,
            start_new_session=True,
            shell=False,
        )
        if process.stdout is None or process.stderr is None:
            process.kill()
            process.wait()
            raise RuntimeError("process output pipes were not created")
        if stdin is not None and process.stdin is not None:
            threading.Thread(
                target=_feed_stdin,
                args=(process.stdin, stdin),
                name=f"odessus-stdin-{process.pid}",
                daemon=True,
            ).start()

        return RunningHostProcess(
            process=process,
            stdout_pipe=process.stdout,
            stderr_pipe=process.stderr,
            output=_BoundedOutput(self.max_output_bytes),
            supervisor=self,
            on_output=on_output,
        )

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        timeout_seconds: float,
        env: Mapping[str, str] | None = None,
    ) -> HostProcessResult:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        try:
            running = self.start(argv, cwd=cwd, env=env)
        except OSError as error:
            return HostProcessResult(
                status="failed",
                process_id=None,
                exit_code=None,
                stdout="",
                stderr="",
                output_truncated=False,
                reason=f"process launch failed: {error}",
            )
        return running.wait(timeout_seconds=timeout_seconds)

    @staticmethod
    def _validate_start(argv: Sequence[str], cwd: Path) -> None:
        if not argv or any(not isinstance(value, str) or not value for value in argv):
            raise ValueError("argv must contain non-empty strings")
        if not cwd.is_absolute() or not cwd.is_dir():
            raise ValueError("cwd must be an existing absolute directory")

    def _terminate_group(self, process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        except PermissionError:
            # Keep the supervisor fail-closed if a platform refuses a group
            # signal: terminate the owned child directly rather than leaving
            # an untracked process behind.
            try:
                process.terminate()
            except ProcessLookupError:
                return
        try:
            process.wait(timeout=self.termination_grace_seconds)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        process.wait()

