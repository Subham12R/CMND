from __future__ import annotations

import hashlib
import io
import json
import re
import select
import subprocess
import uuid
from pathlib import Path
from typing import Callable, Mapping, Protocol, TextIO

from odessus.apple_virtualization import (
    AppleVirtualizationConfig,
    AppleVirtualizationReport,
    apple_virtualization_doctor,
)
from odessus.evidence import EvidenceWriter
from odessus.models import (
    CapabilityReport,
    ExecutionRequest,
    ExecutionResult,
    FileSystemAccess,
    Executor,
    NetworkAccess,
    OperationKind,
    TaskRequirements,
)
from odessus.workspace import WorkspacePathError, resolve_workspace_path


MAX_FRAME_BYTES = 64 * 1024
MAX_OUTPUT_BYTES = 100_000
DEFAULT_STARTUP_TIMEOUT_SECONDS = 20.0
DEFAULT_COMMAND_TIMEOUT_SECONDS = 30.0
DEFAULT_CLEANUP_TIMEOUT_SECONDS = 10.0


class AppleVirtualizationProtocolError(ValueError):
    pass


class HelperProcess(Protocol):
    stdin: TextIO | None
    stdout: TextIO | None
    stderr: TextIO | None

    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...


def _doctor_for_config(
    config: AppleVirtualizationConfig,
) -> AppleVirtualizationReport:
    return apple_virtualization_doctor(config=config)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(65_536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _mount_mode(requirements: TaskRequirements) -> str:
    return (
        "ro"
        if requirements.filesystem == FileSystemAccess.READ_ONLY
        else "rw"
    )


class AppleVirtualizationExecutor:
    """One-shot local Apple Virtualization.framework VM executor."""

    def __init__(
        self,
        workspace_root: Path,
        requirements: TaskRequirements | None,
        config: AppleVirtualizationConfig,
        *,
        session_directory: Path | None = None,
        doctor_fn: Callable[
            [AppleVirtualizationConfig], AppleVirtualizationReport
        ] = _doctor_for_config,
        process_factory: Callable[..., HelperProcess] = subprocess.Popen,
        startup_timeout_seconds: float = DEFAULT_STARTUP_TIMEOUT_SECONDS,
        command_timeout_seconds: float = DEFAULT_COMMAND_TIMEOUT_SECONDS,
        cleanup_timeout_seconds: float = DEFAULT_CLEANUP_TIMEOUT_SECONDS,
        max_frame_bytes: int = MAX_FRAME_BYTES,
        max_output_bytes: int = MAX_OUTPUT_BYTES,
    ) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.requirements = requirements
        self.config = config
        self.session_directory = (
            session_directory.expanduser().resolve()
            if session_directory is not None
            else self.workspace_root.parent
        )
        self.doctor_fn = doctor_fn
        self.process_factory = process_factory
        self.startup_timeout_seconds = startup_timeout_seconds
        self.command_timeout_seconds = command_timeout_seconds
        self.cleanup_timeout_seconds = cleanup_timeout_seconds
        self.max_frame_bytes = max_frame_bytes
        self.max_output_bytes = min(max_output_bytes, MAX_OUTPUT_BYTES)
        self._process: HelperProcess | None = None
        self._rootfs_copy: Path | None = None
        self._evidence: EvidenceWriter | None = None
        self.cleanup_status = "clean"

    def can_run(self, request: ExecutionRequest) -> CapabilityReport:
        if request.operation not in (
            OperationKind.INSPECT_FILE,
            OperationKind.RUN_COMMAND,
        ):
            return CapabilityReport(
                False,
                (f"unsupported operation: {request.operation}",),
            )

        try:
            self.config.validate()
        except ValueError as error:
            return CapabilityReport(False, (str(error),))

        try:
            report = self.doctor_fn(self.config)
        except Exception as error:
            return CapabilityReport(
                False,
                (f"Apple Virtualization readiness probe failed: {type(error).__name__}",),
            )
        if not report.executor_available:
            return CapabilityReport(False, tuple(report.issues))

        requirements = self.requirements
        if requirements is None:
            requirements = TaskRequirements()
        try:
            requirements.validate()
        except ValueError as error:
            return CapabilityReport(False, (str(error),))

        if requirements.network != NetworkAccess.NONE:
            return CapabilityReport(
                False,
                (
                    "Apple Virtualization executor has no network device; "
                    "network access must be none",
                ),
            )

        if request.operation == OperationKind.RUN_COMMAND:
            if not (requirements.shell or requirements.native_processes):
                return CapabilityReport(
                    False,
                    (
                        "command execution requires the task to declare "
                        "'shell' or 'native_processes'",
                    ),
                )
            if not request.argv or any(not value for value in request.argv):
                return CapabilityReport(False, ("argv must not be empty",))
            return CapabilityReport(True, ())

        try:
            path = resolve_workspace_path(
                self.workspace_root,
                request.relative_path,
            )
        except WorkspacePathError:
            return CapabilityReport(False, ("path escapes workspace",))
        if not path.is_file():
            return CapabilityReport(
                False,
                (f"file not found: {request.relative_path}",),
            )
        return CapabilityReport(True, ())

    def execute(
        self,
        request: ExecutionRequest,
        evidence: EvidenceWriter | None = None,
    ) -> ExecutionResult:
        self._evidence = evidence
        report = self.can_run(request)
        if not report.supported:
            return ExecutionResult("blocked", error="; ".join(report.reasons))

        try:
            self._ensure_started()
            if request.operation == OperationKind.RUN_COMMAND:
                return self._execute_command(request)
            return self._execute_inspect_file(request)
        except TimeoutError as error:
            if not self._terminate_owned_process():
                self.cleanup_status = "incomplete"
            detail = f"Apple Virtualization protocol error: {error}"
            self._event(
                "apple_vm_failed",
                {"error": type(error).__name__, "message": str(error)},
            )
            return ExecutionResult("failed", error=detail)
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            if not self._terminate_owned_process():
                self.cleanup_status = "incomplete"
            detail = f"Apple Virtualization protocol error: {error}"
            self._event(
                "apple_vm_failed",
                {"error": type(error).__name__, "message": str(error)},
            )
            return ExecutionResult("failed", error=detail)
        except Exception as error:
            if not self._terminate_owned_process():
                self.cleanup_status = "incomplete"
            self._event(
                "apple_vm_failed",
                {"error": type(error).__name__, "message": str(error)},
            )
            return ExecutionResult(
                "failed",
                error=f"Apple Virtualization execution failed: {error}",
            )

    def close(self) -> None:
        """Stop the owned helper/VM and remove the session rootfs copy."""
        process = self._process
        cleanup_status = self.cleanup_status

        if process is not None:
            try:
                if process.poll() is None:
                    try:
                        response = self._request(
                            {
                                "version": 1,
                                "id": f"shutdown-{uuid.uuid4().hex}",
                                "op": "shutdown",
                            },
                            timeout=self.cleanup_timeout_seconds,
                        )
                        if response.get("status") != "shutdown":
                            raise AppleVirtualizationProtocolError(
                                "helper did not acknowledge shutdown"
                            )
                    except Exception as error:
                        cleanup_status = "incomplete"
                        self._event(
                            "apple_vm_cleanup_failed",
                            {
                                "error": type(error).__name__,
                                "message": str(error),
                            },
                        )
                if not self._reap_process(process):
                    cleanup_status = "incomplete"
            finally:
                self._close_streams(process)
                self._process = None

        if self._rootfs_copy is not None:
            try:
                self._rootfs_copy.unlink(missing_ok=True)
                if self._rootfs_copy.exists():
                    cleanup_status = "incomplete"
            except OSError as error:
                cleanup_status = "incomplete"
                self._event(
                    "apple_vm_cleanup_failed",
                    {
                        "error": type(error).__name__,
                        "message": str(error),
                    },
                )
            self._rootfs_copy = None

        self.cleanup_status = cleanup_status
        if cleanup_status == "clean":
            self._event("apple_vm_shutdown", {"cleanup_status": "clean"})
        else:
            self._event(
                "apple_vm_cleanup_failed",
                {"cleanup_status": "incomplete"},
            )

    def _ensure_started(self) -> None:
        if self._process is not None:
            return

        self.config.validate()
        self.session_directory.mkdir(parents=True, exist_ok=True)
        rootfs_copy = self.session_directory / "apple-vm-rootfs.ext4"
        if rootfs_copy.resolve() == self.config.rootfs.resolve():
            raise AppleVirtualizationProtocolError(
                "rootfs copy must differ from template"
            )
        rootfs_copy.unlink(missing_ok=True)
        self._rootfs_copy = rootfs_copy
        import shutil

        shutil.copyfile(self.config.rootfs, rootfs_copy)
        rootfs_digest = _sha256_file(rootfs_copy)
        template_digest = _sha256_file(self.config.rootfs)
        payload = {
            "isolation_mode": "apple_virtualization",
            "helper": str(self.config.executor),
            "kernel_sha256": f"sha256:{_sha256_file(self.config.kernel)}",
            "rootfs_template_sha256": f"sha256:{template_digest}",
            "rootfs_copy_sha256": f"sha256:{rootfs_digest}",
            "memory_mib": self.config.memory_mib,
            "vcpus": self.config.vcpu_count,
            "network_devices": [],
            "workspace_mode": _mount_mode(
                self.requirements or TaskRequirements()
            ),
        }
        self._event("apple_vm_starting", payload)

        argv = [
            str(self.config.executor),
            "--kernel",
            str(self.config.kernel),
            "--rootfs-template",
            str(self.config.rootfs),
            "--rootfs-copy",
            str(rootfs_copy),
            "--workspace",
            str(self.workspace_root),
            "--workspace-mode",
            payload["workspace_mode"],
            "--memory-mib",
            str(self.config.memory_mib),
            "--vcpus",
            str(self.config.vcpu_count),
            "--vsock-port",
            str(self.config.vsock_port),
        ]
        self._process = self.process_factory(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            close_fds=True,
        )
        try:
            response = self._request(
                {
                    "version": 1,
                    "id": f"ready-{uuid.uuid4().hex}",
                    "op": "ready",
                },
                timeout=self.startup_timeout_seconds,
            )
            if (
                response.get("status") != "ready"
                or response.get("isolation_mode") != "apple_virtualization"
            ):
                raise AppleVirtualizationProtocolError(
                    "helper did not report Apple VM readiness"
                )
        except Exception:
            self._terminate_owned_process()
            raise

        self._event(
            "apple_vm_ready",
            {
                "isolation_mode": "apple_virtualization",
                "network_devices": [],
                "helper": str(self.config.executor),
            },
        )

    def _execute_command(self, request: ExecutionRequest) -> ExecutionResult:
        response = self._request(
            self._execution_payload(request.argv),
            timeout=self._command_timeout(),
        )
        return self._result_from_response(response)

    def _execute_inspect_file(
        self,
        request: ExecutionRequest,
    ) -> ExecutionResult:
        path = resolve_workspace_path(
            self.workspace_root,
            request.relative_path,
        )
        expected_sha = _sha256_file(path)
        relative = path.relative_to(self.workspace_root).as_posix()
        response = self._request(
            self._execution_payload(
                ("sha256sum", f"/workspace/{relative}"),
            ),
            timeout=self._command_timeout(),
        )
        result = self._result_from_response(response)
        if result.status != "succeeded":
            return result

        stdout = response.get("stdout", "")
        actual_sha = stdout.strip().split(maxsplit=1)[0] if stdout.strip() else ""
        actual_sha = actual_sha.removeprefix("sha256:")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", actual_sha):
            detail = "sandbox mismatch: guest returned an invalid checksum"
            self._event("apple_vm_failed", {"error": detail})
            return ExecutionResult("failed", error=detail)
        if actual_sha.lower() != expected_sha:
            detail = f"sandbox mismatch: guest={actual_sha} host={expected_sha}"
            self._event("apple_vm_failed", {"error": detail})
            return ExecutionResult("failed", error=detail)

        digest = f"sha256:{expected_sha}"
        self._event(
            "apple_vm_command_finished",
            {"operation": "inspect_file", "sha256": expected_sha},
        )
        return ExecutionResult("succeeded", value=digest)

    def _execution_payload(self, argv: tuple[str, ...]) -> dict[str, object]:
        return {
            "version": 1,
            "id": f"exec-{uuid.uuid4().hex}",
            "op": "exec",
            "argv": list(argv),
            "cwd": "/workspace",
            "timeout_ms": self._command_timeout_ms(),
            "max_output_bytes": self.max_output_bytes,
        }

    def _command_timeout(self) -> float:
        requested = (
            float(self.requirements.max_duration_seconds)
            if self.requirements is not None
            else DEFAULT_COMMAND_TIMEOUT_SECONDS
        )
        return min(requested, self.command_timeout_seconds)

    def _command_timeout_ms(self) -> int:
        return max(1, min(120_000, int(self._command_timeout() * 1000)))

    def _result_from_response(self, response: Mapping[str, object]) -> ExecutionResult:
        stdout = response.get("stdout", "")
        stderr = response.get("stderr", "")
        if stdout is None:
            stdout = ""
        if stderr is None:
            stderr = ""
        if not isinstance(stdout, str) or not isinstance(stderr, str):
            raise AppleVirtualizationProtocolError(
                "helper response output must be strings"
            )
        self._write_output(stdout, stderr)
        exit_code = response.get("exit_code")
        status = response.get("status")
        error = response.get("error")
        if (
            not isinstance(exit_code, int)
            or isinstance(exit_code, bool)
            or not isinstance(status, str)
            or status not in {"succeeded", "failed"}
        ):
            raise AppleVirtualizationProtocolError(
                "helper response is missing execution status"
            )
        if status == "succeeded" and exit_code == 0:
            self._event(
                "apple_vm_command_finished",
                {
                    "operation": "run_command",
                    "exit_code": exit_code,
                    "stdout_bytes": len(stdout.encode()),
                    "stderr_bytes": len(stderr.encode()),
                    "output_truncated": response.get(
                        "output_truncated", False
                    ),
                },
            )
            return ExecutionResult("succeeded")

        detail = str(error) if isinstance(error, str) and error else ""
        if not detail:
            detail = f"command exited {exit_code}"
        self._event(
            "apple_vm_failed",
            {
                "operation": "run_command",
                "exit_code": exit_code,
                "stderr_tail": stderr.strip()[-200:],
            },
        )
        return ExecutionResult("failed", value=str(exit_code), error=detail)

    def _request(
        self,
        request: Mapping[str, object],
        *,
        timeout: float,
    ) -> dict[str, object]:
        process = self._process
        if process is None or process.stdin is None:
            raise AppleVirtualizationProtocolError("helper is not running")
        line = json.dumps(request, separators=(",", ":"), sort_keys=True)
        if len(line.encode("utf-8")) + 1 > self.max_frame_bytes:
            raise AppleVirtualizationProtocolError("request frame is too large")
        try:
            process.stdin.write(line + "\n")
            process.stdin.flush()
        except (BrokenPipeError, OSError) as error:
            raise AppleVirtualizationProtocolError(
                f"helper stdin failed: {error}"
            ) from error
        response = self._read_response(process, timeout=timeout)
        if response.get("id") != request.get("id"):
            raise AppleVirtualizationProtocolError(
                "helper response id does not match request"
            )
        return response

    def _read_response(
        self,
        process: HelperProcess,
        *,
        timeout: float,
    ) -> dict[str, object]:
        stream = process.stdout
        if stream is None:
            raise AppleVirtualizationProtocolError("helper stdout is unavailable")
        if hasattr(stream, "fileno"):
            try:
                ready, _, _ = select.select([stream], [], [], timeout)
            except (OSError, ValueError, io.UnsupportedOperation):
                ready = [stream]
            if not ready:
                raise TimeoutError(f"helper response timed out after {timeout:g}s")
        line = stream.readline(self.max_frame_bytes + 1)
        if not line:
            raise AppleVirtualizationProtocolError("helper closed stdout")
        if not line.endswith("\n"):
            raise AppleVirtualizationProtocolError("helper response is not a frame")
        if len(line.encode("utf-8")) > self.max_frame_bytes:
            raise AppleVirtualizationProtocolError("response frame is too large")
        try:
            value = json.loads(line)
        except json.JSONDecodeError as error:
            raise AppleVirtualizationProtocolError(
                "helper response is not valid JSON"
            ) from error
        if not isinstance(value, dict):
            raise AppleVirtualizationProtocolError("helper response is not an object")
        allowed = {
            "version",
            "id",
            "status",
            "isolation_mode",
            "exit_code",
            "stdout",
            "stderr",
            "output_truncated",
            "error",
        }
        unexpected = set(value) - allowed
        if unexpected:
            raise AppleVirtualizationProtocolError(
                "helper response contains unexpected field: "
                f"{sorted(unexpected)[0]}"
            )
        if value.get("version") != 1:
            raise AppleVirtualizationProtocolError(
                "helper response protocol version is unsupported"
            )
        if not isinstance(value.get("id"), str) or not value["id"]:
            raise AppleVirtualizationProtocolError("helper response id is invalid")
        if not isinstance(value.get("status"), str):
            raise AppleVirtualizationProtocolError(
                "helper response status is invalid"
            )
        if value["status"] not in {"ready", "succeeded", "failed", "shutdown"}:
            raise AppleVirtualizationProtocolError(
                "helper response status is invalid"
            )
        for key in ("stdout", "stderr"):
            if key in value and not isinstance(value[key], str):
                raise AppleVirtualizationProtocolError(
                    f"helper response {key} is invalid"
                )
        if "output_truncated" in value and not isinstance(
            value["output_truncated"], bool
        ):
            raise AppleVirtualizationProtocolError(
                "helper response output_truncated is invalid"
            )
        if "exit_code" in value and (
            not isinstance(value["exit_code"], int)
            or isinstance(value["exit_code"], bool)
        ):
            raise AppleVirtualizationProtocolError(
                "helper response exit_code is invalid"
            )
        return value

    def _write_output(self, stdout: str, stderr: str) -> None:
        if self._evidence is not None:
            self._evidence.write_text_file("stdout.txt", stdout)
            self._evidence.write_text_file("stderr.txt", stderr)

    def _event(self, kind: str, payload: Mapping[str, object]) -> None:
        if self._evidence is not None:
            self._evidence.record_event(
                kind,
                {**payload, "isolation_mode": "apple_virtualization"},
            )

    def _terminate_owned_process(self) -> bool:
        process = self._process
        if process is None:
            return True
        if process.poll() is not None:
            self._close_streams(process)
            self._process = None
            return True
        try:
            process.terminate()
            if self._reap_process(process):
                self._close_streams(process)
                self._process = None
                return True
        except OSError:
            pass
        try:
            process.kill()
            clean = self._reap_process(process)
        except OSError:
            clean = False
        self._close_streams(process)
        if clean:
            self._process = None
        return clean

    @staticmethod
    def _reap_process(process: HelperProcess) -> bool:
        if process.poll() is not None:
            return True
        try:
            process.wait(timeout=5.0)
            return process.poll() is not None
        except subprocess.TimeoutExpired:
            try:
                process.terminate()
                process.wait(timeout=2.0)
                return process.poll() is not None
            except (OSError, subprocess.TimeoutExpired):
                try:
                    process.kill()
                    process.wait(timeout=2.0)
                    return process.poll() is not None
                except (OSError, subprocess.TimeoutExpired):
                    return False

    @staticmethod
    def _close_streams(process: HelperProcess) -> None:
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
