from __future__ import annotations

import hashlib
import subprocess
import uuid
from pathlib import Path
from typing import Callable

from odessus.microvm import MicrovmDoctorReport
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
) -> MicrovmDoctorReport:
    """Truthful daemon reachability check; no daemon is never hidden."""
    run = runner or _default_runner
    try:
        result = run([docker_bin, "info", "--format", "{{.ServerVersion}}"], 5.0)
    except OSError:
        return MicrovmDoctorReport(
            available=False,
            issues=(f"Docker CLI {docker_bin!r} is not installed or not runnable",),
        )

    if result.returncode == 0:
        return MicrovmDoctorReport(available=True, issues=())

    detail = (result.stderr or "").strip().splitlines()
    issue = (
        detail[0]
        if detail
        else "Docker daemon is not reachable"
    )
    return MicrovmDoctorReport(available=False, issues=(f"Docker {issue}",))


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
        image: str = DEFAULT_IMAGE,
        docker_bin: str = "docker",
        memory_mb: int = DEFAULT_MEMORY_MB,
        pids_limit: int = DEFAULT_PIDS_LIMIT,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        runner: CommandRunner | None = None,
    ) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.requirements = requirements
        self.image = image
        self.docker_bin = docker_bin
        self.memory_mb = memory_mb
        self.pids_limit = pids_limit
        self.timeout_seconds = timeout_seconds
        self._run_command: CommandRunner = runner or _default_runner

    def _run(self, args, timeout=None):
        return self._run_command(
            [self.docker_bin, *args],
            self.timeout_seconds if timeout is None else timeout,
        )

    def _event(self, evidence, kind, payload):
        if evidence is not None:
            evidence.record_event(kind, payload)

    def can_run(self, request: ExecutionRequest) -> CapabilityReport:
        if request.operation != OperationKind.INSPECT_FILE:
            return CapabilityReport(
                False,
                (f"unsupported operation: {request.operation}",),
            )

        daemon = docker_doctor(docker_bin=self.docker_bin, runner=self._run_command)
        if not daemon.available:
            return CapabilityReport(False, tuple(daemon.issues))

        image_check = self._run(["image", "inspect", self.image], 10.0)
        if image_check.returncode != 0:
            return CapabilityReport(
                False,
                (
                    f"docker image {self.image} is not present locally; "
                    "pull it explicitly before running",
                ),
            )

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

        path = resolve_workspace_path(self.workspace_root, request.relative_path)
        expected_sha = hashlib.sha256(path.read_bytes()).hexdigest()

        container_name = f"odessus-{uuid.uuid4().hex[:12]}"
        readonly = (
            self.requirements is None
            or self.requirements.filesystem == FileSystemAccess.READ_ONLY
        )
        mount_mode = "ro" if readonly else "rw"

        args = [
            "run",
            "--rm",
            "--name",
            container_name,
            "--network",
            "none",
            "--memory",
            f"{self.memory_mb}m",
            "--pids-limit",
            str(self.pids_limit),
            "-v",
            f"{self.workspace_root}:/workspace:{mount_mode}",
            self.image,
            "sha256sum",
            f"/workspace/{request.relative_path}",
        ]

        self._event(
            evidence,
            "docker_container_started",
            {
                "container": container_name,
                "image": self.image,
                "network": "none",
                "mount_mode": mount_mode,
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
