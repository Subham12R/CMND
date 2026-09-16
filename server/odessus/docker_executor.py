from __future__ import annotations

import hashlib
import subprocess
import uuid
from pathlib import Path
from typing import Callable, Mapping

from odessus.container_runtime import (
    ContainerRuntimeKind,
    ContainerRuntimeReport,
    resolve_container_runtime,
)
from odessus.images import (
    DockerImage,
    DockerImageError,
    parse_docker_image,
    resolve_docker_image,
)
from odessus.models import (
    CapabilityReport,
    ExecutionRequest,
    ExecutionResult,
    FileSystemAccess,
    OperationKind,
    TaskRequirements,
)
from odessus.workspace import WorkspacePathError, resolve_workspace_path


DEFAULT_IMAGE = "ubuntu:24.04"
DEFAULT_MEMORY_MB = 512
DEFAULT_PIDS_LIMIT = 256
DEFAULT_TIMEOUT_SECONDS = 30.0

CommandRunner = Callable[..., "subprocess.CompletedProcess[str]"]


def _default_runner(args, timeout):
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def docker_doctor(
    *,
    docker_bin: str = "docker",
    runner: CommandRunner | None = None,
) -> ContainerRuntimeReport:
    """Truthful daemon check with OrbStack-first production resolution."""
    if runner is None and docker_bin == "docker":
        return resolve_container_runtime()

    run = runner or _default_runner
    try:
        result = run([docker_bin, "info", "--format", "{{.ServerVersion}}"], 5.0)
    except OSError:
        return ContainerRuntimeReport(
            available=False,
            issues=(f"Docker CLI {docker_bin!r} is not installed or not runnable",),
        )

    if result.returncode == 0:
        return ContainerRuntimeReport(
            available=True,
            kind=ContainerRuntimeKind.DOCKER_COMPATIBLE,
            docker_prefix=(docker_bin,),
            server_version=(result.stdout or "").strip() or None,
        )

    detail = (result.stderr or "").strip().splitlines()
    issue = detail[0] if detail else "Docker daemon is not reachable"
    return ContainerRuntimeReport(
        available=False,
        issues=(f"Docker {issue}",),
    )


class DockerExecutor:
    """Tier-2a backend: one-shot container per operation.

    The container is the sandbox: offline network by default, bounded
    memory/pids, workspace mounted read-only unless the task was granted
    write access. Results are cross-checked against an independent host-side
    hash so a tampered mount or image cannot silently fake success.
    """

    def __init__(
        self,
        workspace_root: Path,
        requirements: TaskRequirements | None = None,
        *,
        image: str | DockerImage = DEFAULT_IMAGE,
        docker_bin: str = "docker",
        memory_mb: int = DEFAULT_MEMORY_MB,
        pids_limit: int = DEFAULT_PIDS_LIMIT,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        env: Mapping[str, str] | None = None,
        runner: CommandRunner | None = None,
    ) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.requirements = requirements
        self.image = image.reference if isinstance(image, DockerImage) else image
        self.docker_bin = docker_bin
        self.memory_mb = memory_mb
        self.pids_limit = pids_limit
        self.timeout_seconds = timeout_seconds
        self.env: dict[str, str] = dict(env or {})
        self._container_name: str | None = None
        self._materialized_image: DockerImage | None = None
        self._run_command_fn: CommandRunner = runner or _default_runner
        self._runtime_report: ContainerRuntimeReport | None = None
        if runner is None and docker_bin == "docker":
            self._runtime_report = resolve_container_runtime()
            self._docker_prefix = self._runtime_report.docker_prefix or (docker_bin,)
        else:
            self._docker_prefix = (docker_bin,)

    def _run(self, args, timeout=None):
        return self._run_command_fn(
            [*self._docker_prefix, *args],
            self.timeout_seconds if timeout is None else timeout,
        )

    def _event(self, evidence, kind, payload):
        if evidence is not None:
            evidence.record_event(kind, payload)

    def can_run(self, request: ExecutionRequest) -> CapabilityReport:
        if request.operation not in (
            OperationKind.INSPECT_FILE,
            OperationKind.RUN_COMMAND,
        ):
            return CapabilityReport(
                False,
                (f"unsupported operation: {request.operation}",),
            )

        daemon = self._runtime_report or docker_doctor(
            docker_bin=self.docker_bin, runner=self._run_command_fn
        )
        if self._runtime_report is None:
            self._runtime_report = daemon
        if not daemon.available:
            return CapabilityReport(False, tuple(daemon.issues))

        try:
            pinned = parse_docker_image(self.image)
            self._materialized_image = resolve_docker_image(
                pinned.reference,
                runner=self._run_command_fn,
                docker_prefix=self._docker_prefix,
            )
        except DockerImageError as error:
            return CapabilityReport(False, (str(error),))

        if request.operation == OperationKind.RUN_COMMAND:
            requirements = self.requirements
            granted = bool(
                requirements
                and (requirements.shell or requirements.native_processes)
            )
            if not granted:
                return CapabilityReport(
                    False,
                    (
                        "command execution requires the task to declare "
                        "'shell' or 'native_processes'"
                    ),
                )
            return CapabilityReport(True, ())

        try:
            path = resolve_workspace_path(self.workspace_root, request.relative_path)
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
        evidence=None,
    ) -> ExecutionResult:
        report = self.can_run(request)
        if not report.supported:
            return ExecutionResult("blocked", error="; ".join(report.reasons))

        if request.operation == OperationKind.RUN_COMMAND:
            return self._execute_guest_command(request, evidence)

        return self._execute_inspect_file(request, evidence)

    def _mount_mode(self) -> str:
        readonly = (
            self.requirements is None
            or self.requirements.filesystem == FileSystemAccess.READ_ONLY
        )
        return "ro" if readonly else "rw"

    def _ensure_container(self, evidence) -> str:
        if self._container_name is not None:
            return self._container_name

        image = self._verified_image()
        container_name = f"odessus-{uuid.uuid4().hex[:12]}"
        self._run(
            [
                "create",
                "--name",
                container_name,
                "--network",
                "none",
                "--memory",
                f"{self.memory_mb}m",
                "--pids-limit",
                str(self.pids_limit),
                *[
                    flag
                    for key, value in self.env.items()
                    for flag in ("--env", f"{key}={value}")
                ],
                "-v",
                f"{self.workspace_root}:/workspace:{self._mount_mode()}",
                image.reference,
                "sleep",
                "infinity",
            ]
        )
        self._run(["start", container_name])
        self._container_name = container_name
        self._event(
            evidence,
            "docker_container_started",
            {
                "container": container_name,
                **self._image_evidence(image),
                "network": "none",
                "mount_mode": self._mount_mode(),
            },
        )
        return container_name

    def _verified_image(self) -> DockerImage:
        if self._materialized_image is None:
            raise DockerImageError("Docker image was not verified before execution")
        return self._materialized_image

    def _image_evidence(self, image: DockerImage) -> dict[str, str | None]:
        return {
            "image": image.reference,
            "image_digest": image.digest,
            "runtime": (
                self._runtime_report.kind.value
                if self._runtime_report is not None
                and self._runtime_report.kind is not None
                else None
            ),
        }

    def close(self) -> None:
        """Remove the long-lived container; idempotent."""
        if self._container_name is None:
            return
        name = self._container_name
        self._container_name = None
        try:
            self._run(["rm", "-f", name], 15.0)
        except OSError:
            pass

    def _execute_guest_command(
        self,
        request: ExecutionRequest,
        evidence,
    ) -> ExecutionResult:
        container_name = self._ensure_container(evidence)
        argv = list(request.argv)
        timeout = (
            float(self.requirements.max_duration_seconds)
            if self.requirements
            else self.timeout_seconds
        )

        try:
            result = self._run(["exec", container_name, *argv], timeout)
        except subprocess.TimeoutExpired:
            self._event(
                evidence,
                "docker_exec_failed",
                {"error": f"timed out after {timeout:g}s"},
            )
            return ExecutionResult(
                "failed",
                error=f"command timed out after {timeout:g}s",
                value=None,
            )
        except OSError as error:
            return ExecutionResult("failed", error=f"docker error: {error}")

        stdout = result.stdout or ""
        stderr = result.stderr or ""
        self._write_bounded_output(evidence, stdout, stderr)

        exit_code = result.returncode
        payload = {
            "exit_code": exit_code,
            "stdout_bytes": len(stdout.encode()),
            "stderr_bytes": len(stderr.encode()),
        }

        if exit_code != 0:
            tail = stderr.strip()[-200:]
            self._event(evidence, "docker_exec_failed", {**payload, "tail": tail})
            return ExecutionResult(
                "failed",
                value=str(exit_code),
                error=f"command exited {exit_code}: {tail}",
            )

        self._event(evidence, "docker_exec_finished", payload)
        return ExecutionResult("succeeded")

    def _write_bounded_output(self, evidence, stdout: str, stderr: str) -> None:
        if evidence is None:
            return
        evidence.write_text_file("stdout.txt", stdout)
        evidence.write_text_file("stderr.txt", stderr)

    def _execute_inspect_file(
        self,
        request: ExecutionRequest,
        evidence,
    ) -> ExecutionResult:
        path = resolve_workspace_path(self.workspace_root, request.relative_path)
        expected_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        image = self._verified_image()

        args = [
            "run",
            "--rm",
            "--name",
            f"odessus-{uuid.uuid4().hex[:12]}",
            "--network",
            "none",
            "--memory",
            f"{self.memory_mb}m",
            "--pids-limit",
            str(self.pids_limit),
            "-v",
            f"{self.workspace_root}:/workspace:{self._mount_mode()}",
            image.reference,
            "sha256sum",
            f"/workspace/{request.relative_path}",
        ]

        container_name = args[args.index("--name") + 1]
        self._event(
            evidence,
            "docker_container_started",
            {
                "container": container_name,
                **self._image_evidence(image),
                "network": "none",
                "mount_mode": self._mount_mode(),
            },
        )

        try:
            result = self._run(args)
        except subprocess.TimeoutExpired:
            self._event(evidence, "docker_container_failed", {"error": "timeout"})
            return ExecutionResult(
                "failed",
                error=f"container execution timed out after {self.timeout_seconds:g}s",
            )
        except OSError as error:
            self._event(
                evidence,
                "docker_container_failed",
                {"error": type(error).__name__, "message": str(error)},
            )
            return ExecutionResult("failed", error=f"docker error: {error}")

        if result.returncode != 0:
            stderr_tail = (result.stderr or "").strip()[-200:]
            self._event(
                evidence,
                "docker_container_failed",
                {"exit_code": result.returncode, "stderr_tail": stderr_tail},
            )
            return ExecutionResult(
                "failed",
                error=f"container exited {result.returncode}: {stderr_tail}",
            )

        container_sha = (result.stdout or "").split()[0] if result.stdout else ""
        if container_sha.lower() != expected_sha:
            detail = f"sandbox mismatch: container={container_sha} host={expected_sha}"
            self._event(evidence, "docker_container_failed", {"error": detail})
            return ExecutionResult("failed", error=detail)

        digest = f"sha256:{expected_sha}"
        self._event(
            evidence,
            "docker_container_finished",
            {"container": container_name, "sha256": expected_sha},
        )
        return ExecutionResult("succeeded", value=digest)
