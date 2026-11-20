from __future__ import annotations

import hashlib
import os
import re
import subprocess
import uuid
from pathlib import Path
from typing import Callable, Mapping

from odessus.container_runtime import (
    ContainerRuntimeKind,
    ContainerRuntimeReport,
    resolve_container_runtime,
)
from odessus.egress_policy import EgressAllowlist, EgressAllowlistError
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
    NetworkAccess,
    OperationKind,
    TaskRequirements,
)
from odessus.workspace import WorkspacePathError, resolve_workspace_path


DEFAULT_IMAGE = "ubuntu:24.04"
DEFAULT_MEMORY_MB = 512
DEFAULT_PIDS_LIMIT = 256
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_EXTERNAL_NETWORK = "bridge"
EGRESS_PROXY_ALIAS = "egress-proxy"
EGRESS_PROXY_PORT = 8080
EGRESS_PROXY_CONTAINER_PATH = "/odessus-egress-proxy"
EGRESS_PROXY_MEMORY_MB = 128
EGRESS_PROXY_PIDS_LIMIT = 32
_DOCKER_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}$")
DEFAULT_CPUS = 1.0
TMPFS_FLAGS = ("--tmpfs", "/tmp:rw,nosuid,size=64m")
_USER_RE = re.compile(r"^[0-9]{1,10}(:[0-9]{1,10})?$")
_PROXY_ENV_KEYS = frozenset(
    {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
)

CommandRunner = Callable[..., "subprocess.CompletedProcess[str]"]


class DockerExecutorError(RuntimeError):
    """A Docker lifecycle operation could not be completed safely."""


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
    """Tier-2a backend with offline or enforced allowlisted networking.

    The task container is always isolated from the host. ``none`` uses Docker's
    no-network mode. ``allowlisted`` uses an internal network whose only path
    to the external bridge is a per-session, operator-supplied egress proxy.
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
        cpus: float = DEFAULT_CPUS,
        user: str | None = None,
        env: Mapping[str, str] | None = None,
        allowlist: EgressAllowlist | None = None,
        egress_proxy_binary: Path | None = None,
        external_network: str = DEFAULT_EXTERNAL_NETWORK,
        runner: CommandRunner | None = None,
        session_label: str | None = None,
    ) -> None:
        # Labels every container/network so an interrupted session can be
        # cleaned up precisely: `odessus.session=<id>`.
        self.session_label = session_label
        self.workspace_root = workspace_root.expanduser().resolve()
        self.requirements = requirements
        self.image = image.reference if isinstance(image, DockerImage) else image
        self.docker_bin = docker_bin
        self.memory_mb = memory_mb
        self.pids_limit = pids_limit
        self.timeout_seconds = timeout_seconds
        if not cpus > 0:
            raise ValueError("cpus must be positive")
        if user is not None and not _USER_RE.fullmatch(user):
            raise ValueError("user must be a numeric uid or uid:gid")
        self.cpus = cpus
        self.user = user
        self.env: dict[str, str] = dict(env or {})
        self.allowlist = allowlist or EgressAllowlist()
        self.egress_proxy_binary = (
            egress_proxy_binary.expanduser() if egress_proxy_binary else None
        )
        self.external_network = external_network
        self._container_name: str | None = None
        self._container_created = False
        self._proxy_container_name: str | None = None
        self._proxy_created = False
        self._network_name: str | None = None
        self._network_created = False
        self._materialized_image: DockerImage | None = None
        self._run_command_fn: CommandRunner = runner or _default_runner
        self._runtime_report: ContainerRuntimeReport | None = None
        self.cleanup_status = "clean"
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

    def _run_checked(self, args, timeout=None):
        try:
            result = self._run(args, timeout)
        except (OSError, subprocess.SubprocessError) as error:
            raise DockerExecutorError(
                f"Docker command failed: {type(error).__name__}"
            ) from error
        if result.returncode != 0:
            detail = (result.stderr or "").strip().splitlines()
            suffix = f": {detail[0][:200]}" if detail else ""
            raise DockerExecutorError(
                f"Docker {' '.join(args[:3])} exited {result.returncode}{suffix}"
            )
        return result

    def _event(self, evidence, kind, payload):
        if evidence is not None:
            evidence.record_event(kind, payload)

    def _network_access(self) -> NetworkAccess:
        return self.requirements.network if self.requirements else NetworkAccess.NONE

    def _allowlisted_config_issues(self) -> list[str]:
        issues: list[str] = []
        if self._network_access() != NetworkAccess.ALLOWLISTED:
            return issues

        try:
            self.allowlist.require_non_empty()
        except EgressAllowlistError as error:
            issues.append(str(error))

        binary = self.egress_proxy_binary
        if binary is None:
            issues.append("allowlisted network requires an egress proxy binary")
        elif not binary.is_absolute():
            issues.append("egress proxy binary path must be absolute")
        elif not binary.is_file() or not os.access(binary, os.X_OK):
            issues.append("egress proxy binary is missing or not executable")

        if not _DOCKER_NAME_RE.fullmatch(self.external_network):
            issues.append("egress external network name is invalid")

        overridden = sorted(
            key for key in self.env if key in _PROXY_ENV_KEYS
        )
        if overridden:
            issues.append(
                "allowlisted network does not permit proxy environment overrides: "
                + ", ".join(overridden)
            )
        return issues

    def can_run(self, request: ExecutionRequest) -> CapabilityReport:
        if request.operation not in (
            OperationKind.INSPECT_FILE,
            OperationKind.RUN_COMMAND,
        ):
            return CapabilityReport(
                False,
                (f"unsupported operation: {request.operation}",),
            )

        network_issues = self._allowlisted_config_issues()
        if self._network_access() not in (
            NetworkAccess.NONE,
            NetworkAccess.ALLOWLISTED,
        ):
            network_issues.append(
                f"Docker executor does not support network mode {self._network_access().value}"
            )
        if network_issues:
            return CapabilityReport(False, tuple(network_issues))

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
                        "'shell' or 'native_processes'",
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

    def _is_allowlisted(self) -> bool:
        return self._network_access() == NetworkAccess.ALLOWLISTED

    def _environment_flags(self) -> list[str]:
        values = dict(self.env)
        if self._is_allowlisted():
            proxy = f"http://{EGRESS_PROXY_ALIAS}:{EGRESS_PROXY_PORT}"
            values.update(
                {
                    "HTTP_PROXY": proxy,
                    "HTTPS_PROXY": proxy,
                    "ALL_PROXY": proxy,
                    "NO_PROXY": "",
                    "http_proxy": proxy,
                    "https_proxy": proxy,
                    "all_proxy": proxy,
                    "no_proxy": "",
                }
            )
        return [
            flag
            for key, value in values.items()
            for flag in ("--env", f"{key}={value}")
        ]

    def _label_flags(self) -> list[str]:
        if not self.session_label:
            return []
        return ["--label", f"odessus.session={self.session_label}"]

    def _hardening_flags(self) -> list[str]:
        """Least-privilege flags for the task container (not just the proxy).

        The root filesystem is read-only unless the task declares a compiler or
        package installation, which legitimately write outside the workspace.
        """
        flags = [
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--cpus",
            f"{self.cpus:g}",
        ]
        requirements = self.requirements
        needs_writable_root = bool(
            requirements and (requirements.package_install or requirements.compiler)
        )
        if not needs_writable_root:
            flags += ["--read-only", *TMPFS_FLAGS]
        if self.user is not None:
            flags += ["--user", self.user]
        return flags

    def _network_flags(self) -> list[str]:
        if self._is_allowlisted():
            if self._network_name is None:
                raise DockerExecutorError(
                    "allowlisted Docker network was not prepared"
                )
            return ["--network", self._network_name]
        return ["--network", "none"]

    def _proxy_binary_sha256(self) -> str:
        if self.egress_proxy_binary is None:
            raise DockerExecutorError("egress proxy binary is not configured")
        digest = hashlib.sha256(self.egress_proxy_binary.read_bytes()).hexdigest()
        return f"sha256:{digest}"

    def _network_evidence(self) -> dict[str, object]:
        if not self._is_allowlisted():
            return {
                "network": "none",
                "network_enforcement": "none",
            }
        return {
            "network": "allowlisted",
            "network_enforcement": "internal_proxy",
            "allowlist": list(self.allowlist.values),
            "proxy": EGRESS_PROXY_ALIAS,
            "proxy_container": self._proxy_container_name,
            "external_network": self.external_network,
            "proxy_binary_sha256": self._proxy_binary_sha256(),
        }

    def _prepare_egress(self, name_stem: str, evidence) -> None:
        if not self._is_allowlisted():
            return
        if self._network_name is not None:
            return

        network_name = f"{name_stem}-egress"
        proxy_name = f"{name_stem}-egress-proxy"
        image = self._verified_image()
        binary = self.egress_proxy_binary
        if binary is None:
            raise DockerExecutorError("egress proxy binary is not configured")

        self._network_name = network_name
        self._proxy_container_name = proxy_name
        self._run_checked(
            [
                "network",
                "create",
                *self._label_flags(),
                "--driver",
                "bridge",
                "--internal",
                network_name,
            ],
            15.0,
        )
        self._network_created = True
        self._run_checked(
            [
                "create",
                *self._label_flags(),
                "--name",
                proxy_name,
                "--network",
                network_name,
                "--network-alias",
                EGRESS_PROXY_ALIAS,
                "--read-only",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--pids-limit",
                str(EGRESS_PROXY_PIDS_LIMIT),
                "--memory",
                f"{EGRESS_PROXY_MEMORY_MB}m",
                "--user",
                "65532:65532",
                "--env",
                f"ODESSUS_EGRESS_ALLOWLIST={','.join(self.allowlist.values)}",
                "--volume",
                f"{binary}:{EGRESS_PROXY_CONTAINER_PATH}:ro",
                "--entrypoint",
                EGRESS_PROXY_CONTAINER_PATH,
                image.reference,
            ],
            15.0,
        )
        self._proxy_created = True
        self._run_checked(
            ["network", "connect", self.external_network, proxy_name],
            15.0,
        )
        self._run_checked(["start", proxy_name], 15.0)
        self._event(
            evidence,
            "docker_egress_gateway_started",
            {
                **self._image_evidence(image),
                "network": network_name,
                "proxy_container": proxy_name,
                "external_network": self.external_network,
                "allowlist": list(self.allowlist.values),
            },
        )

    def _ensure_container(self, evidence) -> str:
        if self._container_name is not None:
            return self._container_name

        image = self._verified_image()
        container_name = f"odessus-{uuid.uuid4().hex[:12]}"
        self._prepare_egress(container_name, evidence)
        self._run_checked(
            [
                "create",
                *self._label_flags(),
                "--name",
                container_name,
                *self._network_flags(),
                "--memory",
                f"{self.memory_mb}m",
                "--pids-limit",
                str(self.pids_limit),
                *self._hardening_flags(),
                *self._environment_flags(),
                "-v",
                f"{self.workspace_root}:/workspace:{self._mount_mode()}",
                image.reference,
                "sleep",
                "infinity",
            ]
        )
        self._container_name = container_name
        self._container_created = True
        self._run_checked(["start", container_name])
        self._event(
            evidence,
            "docker_container_started",
            {
                "container": container_name,
                **self._image_evidence(image),
                **self._network_evidence(),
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

    def _remove(self, args: list[str], failures: list[str]) -> bool:
        try:
            result = self._run(args, 15.0)
        except (OSError, subprocess.SubprocessError) as error:
            failures.append(f"{type(error).__name__}: {error}")
            return False
        if result.returncode != 0:
            detail = (result.stderr or "").strip().splitlines()
            failures.append(detail[0][:200] if detail else f"exit {result.returncode}")
            return False
        return True

    def close(self) -> None:
        """Remove task/gateway/network; idempotent and visibly fail-closed."""
        if not (
            self._container_created
            or self._proxy_created
            or self._network_created
        ):
            return

        failures: list[str] = []
        if self._container_created and self._container_name is not None:
            if self._remove(["rm", "-f", self._container_name], failures):
                self._container_created = False
                self._container_name = None
        if self._proxy_created and self._proxy_container_name is not None:
            if self._remove(["rm", "-f", self._proxy_container_name], failures):
                self._proxy_created = False
                self._proxy_container_name = None
        if self._network_created and self._network_name is not None:
            if self._remove(["network", "rm", self._network_name], failures):
                self._network_created = False
                self._network_name = None
        if failures:
            self.cleanup_status = "incomplete"
        else:
            self.cleanup_status = "clean"

    def _execute_guest_command(
        self,
        request: ExecutionRequest,
        evidence,
    ) -> ExecutionResult:
        try:
            container_name = self._ensure_container(evidence)
        except (DockerExecutorError, DockerImageError, OSError) as error:
            self._event(
                evidence,
                "docker_container_failed",
                {"error": type(error).__name__, "message": str(error)},
            )
            return ExecutionResult("failed", error=str(error))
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
        try:
            path = resolve_workspace_path(self.workspace_root, request.relative_path)
            expected_sha = hashlib.sha256(path.read_bytes()).hexdigest()
            image = self._verified_image()
            container_name = f"odessus-{uuid.uuid4().hex[:12]}"
            self._prepare_egress(container_name, evidence)
            args = [
                "run",
                "--rm",
                *self._label_flags(),
                "--name",
                container_name,
                *self._network_flags(),
                "--memory",
                f"{self.memory_mb}m",
                "--pids-limit",
                str(self.pids_limit),
                *self._hardening_flags(),
                *self._environment_flags(),
                "-v",
                f"{self.workspace_root}:/workspace:{self._mount_mode()}",
                image.reference,
                "sha256sum",
                f"/workspace/{request.relative_path}",
            ]
        except (DockerExecutorError, DockerImageError, OSError) as error:
            self._event(
                evidence,
                "docker_container_failed",
                {"error": type(error).__name__, "message": str(error)},
            )
            return ExecutionResult("failed", error=str(error))

        self._event(
            evidence,
            "docker_container_started",
            {
                "container": container_name,
                **self._image_evidence(image),
                **self._network_evidence(),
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
        finally:
            if self._is_allowlisted():
                self.close()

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
