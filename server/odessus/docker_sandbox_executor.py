"""Docker Sandboxes (``sbx``) executor: a per-session microVM, not a container.

Isolation label is ``docker_sandbox`` and is never reported as ``docker``.
Behaviour is built only from commands Docker documents (``sbx create``,
``sbx exec``, ``sbx ls``, ``sbx rm``, ``sbx policy ls``). Anything the
documentation leaves unspecified fails closed and is listed in the plan's
Phase 0 spike; this executor is *unproven* until that spike runs on a host
with ``sbx`` installed.

Facts this design depends on (docs.docker.com/ai/sandboxes, 2026-11-13):

* every sandbox has its own kernel and its own Docker engine;
* outbound TCP goes through a host-side proxy with a **global**, deny-by-default
  policy whose defaults include broad wildcards such as ``*.googleapis.com``;
* the proxy injects credentials, so raw secrets never enter the VM;
* a directly mounted workspace is read-write on the host, so Odessus mounts
  only its own disposable per-session copy.

Consequences enforced here:

* ``network: none`` cannot be guaranteed per sandbox -> blocked (use the
  container tier or the Apple VM for offline work);
* Odessus never edits the operator's global policy; it verifies that every
  host named by ``sbx policy ls`` is inside the operator's explicit allowlist
  and refuses to run otherwise (wildcards and unparseable output both fail);
* secrets are never passed through the environment; use ``sbx secret set``.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import uuid
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Callable, Mapping

from odessus.egress_policy import EgressAllowlist
from odessus.models import (
    CapabilityReport,
    ExecutionRequest,
    ExecutionResult,
    NetworkAccess,
    OperationKind,
    TaskRequirements,
)
from odessus.workspace import WorkspacePathError, resolve_workspace_path

DEFAULT_TIMEOUT_SECONDS = 30.0
LIFECYCLE_TIMEOUT_SECONDS = 120.0
CommandRunner = Callable[..., "subprocess.CompletedProcess[str]"]
_HOST_RE = re.compile(
    r"(?<![\w.*-])"
    r"([a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+)"
    r"(?::(\d{1,5}))?"
    r"(?![\w.-])"
)


def _default_runner(args, timeout):
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        check=False,
    )


class DockerSandboxMode(StrEnum):
    DIRECT_MOUNT = "direct_mount"
    CLONE = "clone"


@dataclass(frozen=True, slots=True)
class SandboxReport:
    available: bool
    issues: tuple[str, ...] = ()
    installed: bool = True
    authenticated: bool = True
    fix: str | None = None
    fallback_mode: str | None = None


@dataclass(frozen=True, slots=True)
class PolicyEvaluation:
    issues: tuple[str, ...]
    rules: tuple[str, ...]


def sbx_doctor(
    *, sbx_bin: str = "sbx", runner: CommandRunner | None = None
) -> SandboxReport:
    """Truthful CLI/daemon reachability check; starts nothing."""
    run = runner or _default_runner
    try:
        result = run([sbx_bin, "--no-input", "ls"], 10.0)
    except (OSError, subprocess.SubprocessError):
        return SandboxReport(
            False,
            (
                f"Docker Sandboxes CLI {sbx_bin!r} is not installed or not runnable "
                "(macOS: brew trust docker/tap && brew install docker/tap/sbx)",
            ),
            installed=False,
            authenticated=False,
            fix="brew trust docker/tap && brew install docker/tap/sbx",
            fallback_mode="docker",
        )
    if result.returncode != 0:
        stderr_lower = (result.stderr or "").lower()
        detail = (result.stderr or "").strip().splitlines()
        suffix = f": {detail[0][:200]}" if detail else ""
        issues = [f"sbx ls exited {result.returncode}{suffix}"]
        not_signed_in = "not signed in" in stderr_lower or "login" in stderr_lower
        if not_signed_in:
            issues.append("sign in to Docker with 'sbx login' (an operator action)")
            return SandboxReport(
                False,
                tuple(issues),
                installed=True,
                authenticated=False,
                fix="Run 'sbx login' to sign in to Docker Sandboxes",
                fallback_mode="docker",
            )
        return SandboxReport(
            False,
            tuple(issues),
            installed=True,
            authenticated=True,
            fix="Start OrbStack or Docker Desktop",
            fallback_mode="docker",
        )
    return SandboxReport(True, installed=True, authenticated=True)


def evaluate_sbx_policy(listing: str, allowlist: EgressAllowlist) -> PolicyEvaluation:
    """Fail closed unless every host in ``sbx policy ls`` is explicitly allowlisted.

    Every line is evaluated, including ones that look like deny rules: free text
    such as "blocked" must never be able to hide an offending host.
    """
    allowed_with_port = {(d.host, d.port) for d in allowlist.destinations}
    allowed_hosts = {d.host for d in allowlist.destinations}
    issues: list[str] = []
    rules: list[str] = []
    for raw in (listing or "").splitlines():
        line = raw.strip().lower()
        if not line:
            continue
        if "*" in line:
            issues.append(f"policy contains a wildcard rule: {raw.strip()[:120]!r}")
        for match in _HOST_RE.finditer(line):
            host, port = match.group(1), match.group(2)
            rules.append(match.group(0))
            if port is not None:
                if (host, int(port)) not in allowed_with_port:
                    issues.append(f"policy allows {host}:{port}, outside the allowlist")
            elif host not in allowed_hosts:
                issues.append(f"policy allows {host}, outside the allowlist")
    if not rules and not issues:
        issues.append("policy listing had no recognizable allow rules")
    return PolicyEvaluation(tuple(dict.fromkeys(issues)), tuple(dict.fromkeys(rules)))


def _exit_error(code: int, tail: str) -> str:
    """Per ``sbx exec --help``: 125 = sbx could not run it, 127 = command missing."""
    if code == 125:
        return f"sbx could not run the command (sandbox missing or stopped?): {tail}"
    if code == 127:
        return f"command not found in the sandbox: {tail}"
    return f"command exited {code}: {tail}"


class DockerSandboxExecutor:
    """Tier-2 microVM backend over the ``sbx`` CLI (unproven until Phase 0)."""

    def __init__(
        self,
        workspace_root: Path,
        requirements: TaskRequirements | None = None,
        *,
        allowlist: EgressAllowlist | None = None,
        env: Mapping[str, str] | None = None,
        sbx_bin: str = "sbx",
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        runner: CommandRunner | None = None,
        mode: DockerSandboxMode | str = DockerSandboxMode.DIRECT_MOUNT,
        session_id: str | None = None,
        harness_name: str | None = None,
    ) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.requirements = requirements
        self.allowlist = allowlist or EgressAllowlist()
        self.env = dict(env or {})
        self.sbx_bin = sbx_bin
        self.timeout_seconds = timeout_seconds
        self._run_fn: CommandRunner = runner or _default_runner
        self.mode = DockerSandboxMode(mode)
        self.session_id = session_id
        self.harness_name = harness_name
        self._name: str | None = None
        self._policy: PolicyEvaluation | None = None
        self.cleanup_status = "clean"

    def _run(self, *args: str, timeout: float | None = None):
        return self._run_fn(
            [self.sbx_bin, "--no-input", *args],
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
            return CapabilityReport(False, (f"unsupported operation: {request.operation}",))

        network = self.requirements.network if self.requirements else NetworkAccess.NONE
        if network != NetworkAccess.ALLOWLISTED:
            return CapabilityReport(
                False,
                (
                    "Docker Sandboxes cannot guarantee network none per sandbox; "
                    "use the docker or apple_virtualization backend for offline work",
                ),
            )
        if not self.allowlist.destinations:
            return CapabilityReport(
                False, ("allowlisted network requires at least one host:port destination",)
            )
        if self.env:
            return CapabilityReport(
                False,
                (
                    "Odessus does not place secrets in a sandbox environment; "
                    "register them with 'sbx secret set' so the host proxy injects them",
                ),
            )

        report = sbx_doctor(sbx_bin=self.sbx_bin, runner=self._run_fn)
        if not report.available:
            return CapabilityReport(False, report.issues)

        try:
            listing = self._run("policy", "ls")
        except (OSError, subprocess.SubprocessError) as error:
            return CapabilityReport(False, (f"sbx policy ls failed: {type(error).__name__}",))
        if listing.returncode != 0:
            return CapabilityReport(False, (f"sbx policy ls exited {listing.returncode}",))
        self._policy = evaluate_sbx_policy(listing.stdout or "", self.allowlist)
        if self._policy.issues:
            return CapabilityReport(False, self._policy.issues)

        if request.operation == OperationKind.RUN_COMMAND:
            granted = bool(
                self.requirements
                and (self.requirements.shell or self.requirements.native_processes)
            )
            if not granted:
                return CapabilityReport(
                    False,
                    ("command execution requires the task to declare 'shell' or 'native_processes'",),
                )
            return CapabilityReport(True, ())

        try:
            path = resolve_workspace_path(self.workspace_root, request.relative_path)
        except WorkspacePathError:
            return CapabilityReport(False, ("path escapes workspace",))
        if not path.is_file():
            return CapabilityReport(False, (f"file not found: {request.relative_path}",))
        return CapabilityReport(True, ())

    def execute(self, request: ExecutionRequest, evidence=None) -> ExecutionResult:
        report = self.can_run(request)
        if not report.supported:
            return ExecutionResult("blocked", error="; ".join(report.reasons))

        try:
            self._ensure_sandbox(evidence)
        except RuntimeError as error:
            self._event(evidence, "docker_sandbox_failed", {"message": str(error)})
            return ExecutionResult("failed", error=str(error))

        if request.operation == OperationKind.RUN_COMMAND:
            return self._exec_command(request, evidence)
        return self._exec_inspect(request, evidence)

    def _ensure_sandbox(self, evidence) -> str:
        if self._name is not None:
            return self._name
        if self.session_id:
            clean_sid = re.sub(r"[^a-z0-9]", "", self.session_id.lower())[:12]
            name = f"odessus-{clean_sid}-{uuid.uuid4().hex[:6]}"
        else:
            name = f"odessus-{uuid.uuid4().hex[:12]}"
        create_args = ["create", "--name", name]
        if self.mode == DockerSandboxMode.CLONE:
            create_args.append("--clone")
        create_args.extend(["shell", str(self.workspace_root)])
        try:
            created = self._run(
                *create_args,
                timeout=LIFECYCLE_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as error:
            self._best_effort_remove(name)
            raise RuntimeError(f"sbx create failed: {type(error).__name__}") from error
        if created.returncode != 0:
            self._best_effort_remove(name)
            detail = (created.stderr or "").strip().splitlines()
            suffix = f": {detail[0][:200]}" if detail else ""
            raise RuntimeError(f"sbx create exited {created.returncode}{suffix}")

        self._name = name
        labels: dict[str, str] = {}
        if self.session_id:
            labels["odessus.session"] = self.session_id
        if self.harness_name:
            labels["odessus.harness"] = self.harness_name
        self._event(
            evidence,
            "docker_sandbox_started",
            {
                "sandbox": name,
                "isolation": "docker_sandbox",
                "sandbox_mode": self.mode.value,
                "network": "allowlisted",
                "network_enforcement": "sbx_global_policy_verified",
                "allowlist": list(self.allowlist.values),
                "policy_rules_seen": list(self._policy.rules) if self._policy else [],
                "workspace_mount": (
                    "clone"
                    if self.mode == DockerSandboxMode.CLONE
                    else "disposable_session_copy"
                ),
                "labels": labels,
            },
        )
        return name

    def _best_effort_remove(self, name: str) -> None:
        try:
            self._run("rm", "--force", name, timeout=LIFECYCLE_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError):
            pass

    def _exec(self, argv: tuple[str, ...], timeout: float):
        # ``--workdir`` is documented by ``sbx exec --help``; ``--`` stops sbx
        # from parsing the command's own flags. No shell is involved.
        assert self._name is not None
        return self._run(
            "exec", "--workdir", str(self.workspace_root), self._name, "--", *argv,
            timeout=timeout,
        )

    def _exec_command(self, request, evidence) -> ExecutionResult:
        timeout = (
            float(self.requirements.max_duration_seconds)
            if self.requirements
            else self.timeout_seconds
        )
        try:
            result = self._exec(tuple(request.argv), timeout)
        except subprocess.TimeoutExpired:
            self._event(evidence, "docker_sandbox_exec_failed", {"error": f"timed out after {timeout:g}s"})
            return ExecutionResult("failed", error=f"command timed out after {timeout:g}s")
        except (OSError, subprocess.SubprocessError) as error:
            return ExecutionResult("failed", error=f"sbx error: {type(error).__name__}")

        stdout, stderr = result.stdout or "", result.stderr or ""
        if evidence is not None:
            evidence.write_text_file("stdout.txt", stdout)
            evidence.write_text_file("stderr.txt", stderr)
        payload = {
            "exit_code": result.returncode,
            "stdout_bytes": len(stdout.encode()),
            "stderr_bytes": len(stderr.encode()),
        }
        if result.returncode != 0:
            tail = stderr.strip()[-200:]
            self._event(evidence, "docker_sandbox_exec_failed", {**payload, "tail": tail})
            return ExecutionResult(
                "failed",
                value=str(result.returncode),
                error=_exit_error(result.returncode, tail),
            )
        self._event(evidence, "docker_sandbox_exec_finished", payload)
        return ExecutionResult("succeeded")

    def _exec_inspect(self, request, evidence) -> ExecutionResult:
        try:
            path = resolve_workspace_path(self.workspace_root, request.relative_path)
            expected = hashlib.sha256(path.read_bytes()).hexdigest()
            result = self._exec(("sha256sum", "--", request.relative_path), self.timeout_seconds)
        except subprocess.TimeoutExpired:
            return ExecutionResult("failed", error=f"sandbox execution timed out after {self.timeout_seconds:g}s")
        except (OSError, subprocess.SubprocessError, WorkspacePathError) as error:
            return ExecutionResult("failed", error=f"sbx error: {type(error).__name__}")
        if result.returncode != 0:
            tail = (result.stderr or "").strip()[-200:]
            return ExecutionResult("failed", error=f"sandbox exited {result.returncode}: {tail}")
        sandbox_sha = (result.stdout or "").split()[0] if (result.stdout or "").strip() else ""
        if sandbox_sha.lower() != expected:
            detail = f"sandbox mismatch: sandbox={sandbox_sha} host={expected}"
            self._event(evidence, "docker_sandbox_exec_failed", {"error": detail})
            return ExecutionResult("failed", error=detail)
        self._event(evidence, "docker_sandbox_exec_finished", {"sha256": expected})
        return ExecutionResult("succeeded", value=f"sha256:{expected}")

    def close(self) -> None:
        """Remove the sandbox; idempotent and visibly fail-closed."""
        if self._name is None:
            return
        try:
            result = self._run(
                "rm", "--force", self._name, timeout=LIFECYCLE_TIMEOUT_SECONDS
            )
            removed = result.returncode == 0
        except (OSError, subprocess.SubprocessError):
            removed = False
        if removed:
            self._name = None
            self.cleanup_status = "clean"
        else:
            self.cleanup_status = "incomplete"


def remove_session_sandboxes(
    session_id: str,
    *,
    sbx_bin: str = "sbx",
    runner: CommandRunner | None = None,
) -> tuple[str, ...]:
    """Force-remove every sbx sandbox belonging to ``session_id``."""
    clean_sid = re.sub(r"[^a-z0-9]", "", session_id.lower())[:12]
    if not clean_sid:
        return ()
    prefix = f"odessus-{clean_sid}-"
    run = runner or _default_runner
    try:
        listing = run([sbx_bin, "--no-input", "ls"], 10.0)
    except (OSError, subprocess.SubprocessError):
        return ()
    if listing.returncode != 0:
        return ()
    removed: list[str] = []
    for raw in (listing.stdout or "").splitlines():
        for token in raw.split():
            if token.startswith(prefix):
                try:
                    res = run(
                        [sbx_bin, "--no-input", "rm", "--force", token],
                        LIFECYCLE_TIMEOUT_SECONDS,
                    )
                    if res.returncode == 0:
                        removed.append(token)
                except (OSError, subprocess.SubprocessError):
                    pass
    return tuple(dict.fromkeys(removed))
