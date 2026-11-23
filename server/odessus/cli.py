from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, replace
from pathlib import Path
from typing import Sequence

from odessus.agent_schema import TASK_SCHEMA
from odessus.control_plane import ControlPlane, ControlPlaneUnavailable, LaunchRequest
from odessus.apple_virtualization import (
    APPLE_VIRTUALIZATION_ENV,
    apple_virtualization_doctor,
    load_apple_virtualization_config,
)
from odessus.apple_virtualization_executor import AppleVirtualizationExecutor
from odessus.docker_executor import DockerExecutor, docker_doctor
from odessus.docker_sandbox_executor import DockerSandboxExecutor, DockerSandboxMode, sbx_doctor
from odessus.egress_policy import EgressAllowlist, EgressAllowlistError
from odessus.evidence import EvidenceWriter, _json_default
from odessus.firecracker_executor import FirecrackerExecutor
from odessus.host_capabilities import HostBackendReport, host_backend
from odessus.images import DockerImageError, resolve_docker_image
from odessus.local_backends import prepare_local_backends
from odessus.microvm import FirecrackerConfig, doctor, doctor_host
from odessus.models import (
    AgentCliProfile,
    AgentProfileReadiness,
    ExecutionRequest,
    ExecutionTier,
    ManagedSession,
    ManagedSessionState,
    NetworkAccess,
    OperationKind,
    OutputCursor,
    TaskRequirements,
)
from odessus.policy import decide
from odessus.profile import profile_repository
from odessus.profiles import ProfileService
from odessus.session import SessionOutcome, SessionRunner
from odessus.secrets import SecretsError, load_secrets
from odessus.stdio import default_store, serve_stdio
from odessus.tasks import TaskValidationError, load_task
from odessus.wasmtime_executor import WasmtimeExecutor


EXIT_OK = 0
EXIT_BLOCKED = 2
EXIT_FAILED = 3


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="odessus")
    commands = parser.add_subparsers(dest="command", required=True)

    profile_parser = commands.add_parser("profile")
    profile_parser.add_argument("repository", type=Path)
    profile_parser.add_argument("--json", action="store_true")

    decide_parser = commands.add_parser("decide")
    decide_parser.add_argument("--repository", type=Path, required=True)
    decide_parser.add_argument("--task", type=Path, required=True)
    decide_parser.add_argument("--metadata-only", action="store_true")
    decide_parser.add_argument("--approve-high", action="store_true")
    decide_parser.add_argument("--json", action="store_true")

    wasm = commands.add_parser("wasm")
    wasm_commands = wasm.add_subparsers(dest="wasm_command", required=True)

    probe_parser = wasm_commands.add_parser("probe")
    probe_parser.add_argument("--repository", type=Path, required=True)
    probe_parser.add_argument("--task", type=Path, required=True)
    probe_parser.add_argument("--path", default="package.json")
    probe_parser.add_argument("--json", action="store_true")

    run_parser = commands.add_parser("run")
    run_parser.add_argument("--repository", type=Path, required=True)
    run_parser.add_argument("--task", type=Path, required=True)
    run_parser.add_argument(
        "--path",
        default="package.json",
        help="file inspected when the policy selects the Wasmtime tier",
    )
    run_parser.add_argument("--approve-high", action="store_true")
    run_parser.add_argument(
        "--image",
        default=None,
        help="local digest-pinned Docker image (or ODESSUS_DOCKER_IMAGE)",
    )
    run_parser.add_argument(
        "--allow-host",
        action="append",
        default=None,
        metavar="HOST:PORT",
        help="exact allowlisted Docker egress destination; repeatable",
    )
    run_parser.add_argument(
        "--egress-proxy-binary",
        type=Path,
        default=None,
        help="absolute static Linux egress proxy binary",
    )
    run_parser.add_argument(
        "--sessions-root",
        type=Path,
        default=Path(".odessus/sessions"),
    )
    run_parser.add_argument("--json", action="store_true")
    run_parser.add_argument(
        "--exec",
        dest="exec_command",
        action="store_true",
        help="execute a command inside the isolated backend",
    )
    run_parser.add_argument(
        "--secret",
        action="append",
        dest="secret_keys",
        metavar="KEY",
        default=None,
        help="inject KEY from the local secret store into the backend env",
    )
    run_parser.add_argument(
        "--secrets-file",
        type=Path,
        default=None,
        help=argparse.SUPPRESS,
    )
    run_parser.add_argument("--session-id", default=None, help=argparse.SUPPRESS)
    run_parser.add_argument(
        "--sbx-mode",
        choices=("direct_mount", "clone"),
        default="direct_mount",
        help=argparse.SUPPRESS,
    )
    run_parser.add_argument("--harness", default=None, help=argparse.SUPPRESS)
    run_parser.add_argument("guest_argv", nargs=argparse.REMAINDER)

    agent_parser = commands.add_parser(
        "agent",
        help="run an installed agent CLI under the trusted-host supervisor",
    )
    agent_commands = agent_parser.add_subparsers(
        dest="agent_command",
        required=True,
    )
    agent_discover_parser = agent_commands.add_parser(
        "discover",
        help="discover known agent CLIs and one optional custom executable",
    )
    agent_discover_parser.add_argument("--custom-executable", type=Path)
    agent_discover_parser.add_argument("--json", action="store_true")

    agent_run_parser = agent_commands.add_parser(
        "run",
        help="run one real agent CLI session with bounded live output",
    )
    agent_selector = agent_run_parser.add_mutually_exclusive_group(required=True)
    agent_selector.add_argument("--agent", help="known profile name, such as codex or agy")
    agent_selector.add_argument("--executable", type=Path)
    agent_run_parser.add_argument(
        "--launch-arg",
        action="append",
        dest="launch_args",
        metavar="ARG",
        help="one token in the launch argv; use --launch-arg={prompt}",
    )
    agent_run_parser.add_argument(
        "--version-arg",
        action="append",
        dest="version_args",
        metavar="ARG",
        help="one token in the version probe argv (default: --version)",
    )
    agent_run_parser.add_argument("--repository", type=Path, required=True)
    agent_run_parser.add_argument("--prompt", required=True)
    agent_run_parser.add_argument("--timeout", type=float, default=1800.0)
    agent_run_parser.add_argument("--poll-ms", type=int, default=100)
    agent_run_parser.add_argument("--confirm-trusted-host", action="store_true")
    agent_run_parser.add_argument(
        "--sessions-root",
        type=Path,
        default=Path(".odessus/sessions"),
    )
    agent_run_parser.add_argument("--json", action="store_true")

    schema_parser = commands.add_parser("schema")
    schema_parser.add_argument("artifact", choices=["task"])

    microvm = commands.add_parser("microvm")
    microvm_commands = microvm.add_subparsers(
        dest="microvm_command",
        required=True,
    )

    doctor_parser = microvm_commands.add_parser("doctor")
    doctor_parser.add_argument("--binary", type=Path)
    doctor_parser.add_argument("--kernel", type=Path)
    doctor_parser.add_argument("--rootfs", type=Path)
    doctor_parser.add_argument(
        "--kvm-path",
        type=Path,
        default=Path("/dev/kvm"),
    )
    doctor_parser.add_argument("--json", action="store_true")

    boot_parser = microvm_commands.add_parser("boot")
    boot_parser.add_argument(
        "--sessions-root",
        type=Path,
        default=Path(".odessus/sessions"),
    )
    boot_parser.add_argument("--json", action="store_true")

    docker_cmd = commands.add_parser("docker")
    docker_sub = docker_cmd.add_subparsers(dest="docker_command", required=True)
    docker_doctor_parser = docker_sub.add_parser("doctor")
    docker_doctor_parser.add_argument("--json", action="store_true")
    docker_pin_parser = docker_sub.add_parser(
        "pin",
        help="resolve a locally materialized image to its immutable digest",
    )
    docker_pin_parser.add_argument("--image", required=True)
    docker_pin_parser.add_argument("--json", action="store_true")

    sandbox = commands.add_parser(
        "sandbox",
        help="Docker Sandboxes (sbx) microVM backend",
    )
    sandbox_sub = sandbox.add_subparsers(dest="sandbox_command", required=True)
    sandbox_doctor_parser = sandbox_sub.add_parser("doctor")
    sandbox_doctor_parser.add_argument("--json", action="store_true")

    virtualization = commands.add_parser("virtualization")
    virtualization_sub = virtualization.add_subparsers(
        dest="virtualization_command", required=True
    )
    virtualization_doctor = virtualization_sub.add_parser("doctor")
    virtualization_doctor.add_argument("--executor", type=Path)
    virtualization_doctor.add_argument("--kernel", type=Path)
    virtualization_doctor.add_argument("--rootfs", type=Path)
    virtualization_doctor.add_argument("--json", action="store_true")

    tui_parser = commands.add_parser(
        "tui",
        help="launch the local OpenTUI operator interface",
    )
    tui_parser.add_argument(
        "--auto-start-backends",
        action="store_true",
        help="start an installed, stopped OrbStack before opening the TUI",
    )

    backends = commands.add_parser(
        "backends",
        help="inspect local execution backend readiness",
    )
    backends_sub = backends.add_subparsers(
        dest="backends_command",
        required=True,
    )
    backend_doctor = backends_sub.add_parser("doctor")
    backend_doctor.add_argument("--auto-start", action="store_true")
    backend_doctor.add_argument("--json", action="store_true")
    doctor_top = commands.add_parser(
        "doctor",
        help="check everything Odessus needs, with the command that fixes each gap",
    )
    doctor_top.add_argument("--json", action="store_true")

    evidence_cmd = commands.add_parser("evidence", help="inspect session evidence")
    evidence_sub = evidence_cmd.add_subparsers(dest="evidence_command", required=True)
    verify_parser = evidence_sub.add_parser(
        "verify",
        help="verify a session's hash-chained events and recorded artifacts",
    )
    verify_parser.add_argument("path", type=Path, help="session or evidence directory")
    verify_parser.add_argument("--json", action="store_true")

    tree_cmd = commands.add_parser(
        "tree",
        help="inspect workspace Merkle tree, error provenance, and rollback",
    )
    tree_sub = tree_cmd.add_subparsers(dest="tree_command", required=True)

    trace_error_parser = tree_sub.add_parser(
        "trace-error",
        help="trace error provenance and culprit chunks in active session",
    )
    trace_error_parser.add_argument(
        "workspace",
        type=Path,
        nargs="?",
        default=Path("."),
        help="workspace directory (default: current directory)",
    )
    trace_error_parser.add_argument(
        "--workspace",
        dest="workspace_flag",
        type=Path,
        default=None,
        help="workspace directory",
    )
    trace_error_parser.add_argument("--json", action="store_true")

    rollback_parser = tree_sub.add_parser(
        "rollback",
        help="rollback workspace to a previous merkle root",
    )
    rollback_parser.add_argument("root_hash", help="merkle root hash to roll back to")
    rollback_parser.add_argument(
        "relative_path",
        nargs="?",
        default=None,
        help="optional relative path to roll back",
    )
    rollback_parser.add_argument(
        "--workspace",
        type=Path,
        default=Path("."),
        help="workspace directory (default: current directory)",
    )
    rollback_parser.add_argument("--json", action="store_true")

    commands.add_parser(
        "tui-adapter",
        help=argparse.SUPPRESS,
    )

    return parser


def _dumps(value: object) -> str:
    return json.dumps(value, default=_json_default, indent=2)


def _print_json(value: object) -> None:
    print(_dumps(value))


def _decision_document(decision) -> dict[str, object]:
    return {
        "selected_tier": decision.selected_tier,
        "selected_backend": decision.selected_backend,
        "execution_mode": decision.execution_mode,
        "isolation_mode": decision.isolation_mode,
        "reasons": list(decision.reasons),
        "denied_capabilities": list(decision.denied_capabilities),
        "approval_required": decision.approval_required,
    }


def _outcome_document(outcome: SessionOutcome) -> dict[str, object]:
    return {
        "session_id": outcome.session_id,
        "decision": _decision_document(outcome.decision),
        "result": {
            "status": outcome.result.status,
            "value": outcome.result.value,
            "error": outcome.result.error,
        },
        "original_unchanged": outcome.original_unchanged,
        "cleanup_status": outcome.cleanup_status,
        "evidence": {
            "session_directory": str(outcome.session_directory),
            "decision": str(outcome.session_directory / "decision.json"),
            "events": str(outcome.session_directory / "events.jsonl"),
            "result": str(outcome.session_directory / "result.json"),
        },
    }


def _exit_code_for_status(status: str) -> int:
    if status == "succeeded":
        return EXIT_OK
    if status == "blocked":
        return EXIT_BLOCKED
    return EXIT_FAILED


def run_profile(args) -> int:
    profile = profile_repository(args.repository)

    if args.json:
        _print_json(asdict(profile))
        return EXIT_OK

    print(f"languages: {', '.join(profile.languages) or 'none'}")
    print(f"package_manager: {profile.package_manager or 'none'}")
    print(f"test_runner: {profile.test_runner or 'none'}")
    print(f"native_dependencies: {profile.native_dependencies}")
    print(f"docker_files: {profile.docker_files}")
    print(f"lockfiles: {', '.join(profile.lockfiles) or 'none'}")
    print(f"repository_size_bytes: {profile.repository_size_bytes}")
    return EXIT_OK


def run_decide(args) -> int:
    requirements = load_task(args.task)
    decision = decide(
        requirements,
        profile_repository(args.repository),
        metadata_only=args.metadata_only,
        approval_granted=args.approve_high,
    )

    if args.json:
        _print_json(_decision_document(decision))
    else:
        print(f"tier: {decision.selected_tier.value}")
        print(f"backend: {decision.selected_backend.value}")
        for reason in decision.reasons:
            print(f"- {reason}")

    if decision.selected_tier == ExecutionTier.BLOCKED:
        return EXIT_BLOCKED
    return EXIT_OK


def run_wasm_probe(args) -> int:
    requirements = load_task(args.task)
    runner = SessionRunner(
        executors={"wasmtime": lambda ws, req: WasmtimeExecutor(ws)}
    )
    outcome = runner.run(
        args.repository,
        requirements,
        request=ExecutionRequest(OperationKind.INSPECT_FILE, args.path),
    )

    if args.json:
        _print_json(_outcome_document(outcome))
    else:
        print(f"tier: {outcome.decision.selected_tier.value}")
        print(f"status: {outcome.result.status}")
        if outcome.result.value is not None:
            print(f"value: {outcome.result.value}")
        if outcome.result.error:
            print(f"error: {outcome.result.error}")

    return _exit_code_for_status(outcome.result.status)


def _host_backend_document(report: HostBackendReport) -> dict[str, object]:
    return {
        "mode": report.mode.value if report.mode is not None else None,
        "host_system": report.host_system,
        "architecture": report.architecture,
        "ready": report.ready,
        "issues": list(report.issues),
    }


def run_microvm_doctor(args) -> int:
    provided = (
        args.binary is not None,
        args.kernel is not None,
        args.rootfs is not None,
    )

    if all(provided):
        config = FirecrackerConfig(
            binary=args.binary,
            kernel=args.kernel,
            rootfs=args.rootfs,
        )
        host_report = host_backend(
            kvm_path=args.kvm_path,
            firecracker_config=config,
        )
        report = doctor(config, kvm_path=args.kvm_path)
        issues = list(report.issues)
        available = report.available
    else:
        # Host-first diagnosis: the Linux/KVM verdict needs no asset paths.
        host_report = host_backend()
        firecracker_host_report = doctor_host(kvm_path=args.kvm_path)
        asset_names = ("binary", "kernel", "rootfs")
        missing = [
            f"asset not provided: --{name}"
            for name, given in zip(asset_names, provided)
            if not given
        ]
        issues = list(firecracker_host_report.issues) + missing
        available = False

    if args.json:
        _print_json(
            {
                "available": available,
                "issues": issues,
                "host_backend": _host_backend_document(host_report),
            }
        )
    elif available:
        print("microVM host is ready")
    else:
        print("microVM host is unavailable")
        for issue in issues:
            print(f"- {issue}")

    return EXIT_OK if available else EXIT_BLOCKED


REQUIRED_FIRECRACKER_ENV = (
    "ODESSUS_FIRECRACKER_BIN",
    "ODESSUS_FIRECRACKER_KERNEL",
    "ODESSUS_FIRECRACKER_ROOTFS",
)


def run_microvm_boot(args) -> int:
    """Boot probe: start a configured Firecracker microVM and shut it down.

    Never presents anything other than a real configured Firecracker process
    as a microVM: missing environment assets or failed doctor checks yield a
    structured unavailable result instead of a host-subprocess fallback.
    """
    values = {name: os.environ.get(name) for name in REQUIRED_FIRECRACKER_ENV}
    missing = [name for name, value in values.items() if not value]

    issues: list[str] = []
    config: FirecrackerConfig | None = None

    if missing:
        issues = [f"missing environment asset: {name}" for name in missing]
    else:
        config = FirecrackerConfig(
            binary=Path(values["ODESSUS_FIRECRACKER_BIN"]),
            kernel=Path(values["ODESSUS_FIRECRACKER_KERNEL"]),
            rootfs=Path(values["ODESSUS_FIRECRACKER_ROOTFS"]),
        )
        report = doctor(config)
        if not report.available:
            issues = list(report.issues)

    if issues or config is None:
        document = {"isolation_mode": "unavailable", "issues": issues}
        if args.json:
            _print_json(document)
        else:
            print("microVM host is unavailable")
            for issue in issues:
                print(f"- {issue}")
        return EXIT_BLOCKED

    session_directory = args.sessions_root / uuid.uuid4().hex
    evidence = EvidenceWriter(session_directory)
    executor = FirecrackerExecutor(config, session_directory)

    started_at = time.monotonic()
    try:
        launch = executor.start(evidence=evidence)
        elapsed = time.monotonic() - started_at
    except Exception as error:
        executor.stop()
        document = {
            "isolation_mode": "firecracker",
            "booted": False,
            "error": f"{type(error).__name__}: {error}",
            "evidence": str(session_directory),
        }
        evidence.write_json("result.json", document)
        if args.json:
            _print_json(document)
        else:
            print(f"microVM boot failed: {document['error']}")
        return EXIT_FAILED
    finally:
        executor.stop()

    document = {
        "isolation_mode": "firecracker",
        "booted": launch.started,
        "readiness_seconds": round(elapsed, 3),
        "socket_path": (
            str(launch.socket_path) if launch.socket_path else None
        ),
        "issues": list(launch.issues),
        "evidence": {
            "session_directory": str(session_directory),
            "events": str(evidence.events_path),
            "result": str(session_directory / "result.json"),
        },
    }
    evidence.write_json("result.json", document)

    if args.json:
        _print_json(document)
    else:
        print(f"microVM booted in {document['readiness_seconds']}s")
        print(f"socket: {document['socket_path']}")

    return EXIT_OK if launch.started else EXIT_BLOCKED


def _docker_options(args, secret_env: dict[str, str]) -> dict[str, object]:
    options: dict[str, object] = {"env": secret_env}

    image = args.image
    if image is None:
        image = os.environ.get("ODESSUS_DOCKER_IMAGE")
    if image is not None:
        options["image"] = image

    configured_hosts = args.allow_host
    if configured_hosts is not None:
        try:
            options["allowlist"] = EgressAllowlist.from_values(configured_hosts)
        except EgressAllowlistError as error:
            raise TaskValidationError(f"invalid Docker allowlist: {error}") from error
    else:
        hosts_csv = os.environ.get("ODESSUS_DOCKER_ALLOW_HOSTS")
        if hosts_csv is not None:
            try:
                options["allowlist"] = EgressAllowlist.from_csv(hosts_csv)
            except EgressAllowlistError as error:
                raise TaskValidationError(
                    f"invalid Docker allowlist: {error}"
                ) from error

    proxy_binary = args.egress_proxy_binary
    if proxy_binary is None:
        configured_proxy = os.environ.get("ODESSUS_DOCKER_EGRESS_PROXY_BINARY")
        if configured_proxy is not None:
            proxy_binary = Path(configured_proxy)
    if proxy_binary is not None:
        options["egress_proxy_binary"] = proxy_binary

    external_network = os.environ.get("ODESSUS_DOCKER_EGRESS_EXTERNAL_NETWORK")
    if external_network is not None:
        options["external_network"] = external_network

    # Real agent runs outlast the 30 s / 512 MB defaults meant for probes.
    for env_name, option, cast in (
        ("ODESSUS_DOCKER_TIMEOUT_SECONDS", "timeout_seconds", float),
        ("ODESSUS_DOCKER_MEMORY_MB", "memory_mb", int),
    ):
        raw = os.environ.get(env_name)
        if raw is None:
            continue
        try:
            value = cast(raw)
        except ValueError as error:
            raise TaskValidationError(f"{env_name} must be a number") from error
        if value <= 0:
            raise TaskValidationError(f"{env_name} must be positive")
        options[option] = value
    return options


def run_task(args) -> int:
    """Agent entry point: one JSON object on stdout, fixed exit codes.

    Odessus executes policy decisions, never agent intent: whatever an agent
    requests is validated, routed through the deterministic engine, and
    answered with evidence or a structured refusal.
    """
    requirements = load_task(args.task)

    secret_env: dict[str, str] = {}
    if args.secret_keys:
        store = load_secrets(args.secrets_file)
        missing = [key for key in args.secret_keys if key not in store]
        if missing:
            raise SecretsError(
                f"missing keys in secret store: {', '.join(missing)}"
            )
        secret_env = {key: store[key] for key in args.secret_keys}

    argv = tuple(token for token in args.guest_argv if token != "--")
    if args.exec_command and not argv:
        raise TaskValidationError(
            "no command given: add '-- <command...>' after --exec"
        )
    if argv:
        if not (requirements.shell or requirements.native_processes):
            raise TaskValidationError(
                "command execution requires 'shell' or 'native_processes' "
                "in the task request"
            )
        request = ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=argv)
    else:
        request = ExecutionRequest(OperationKind.INSPECT_FILE, args.path)

    apple_config, apple_config_issues = load_apple_virtualization_config()
    apple_report = apple_virtualization_doctor(
        config=apple_config,
        config_issues=apple_config_issues,
    )
    docker_options = _docker_options(args, secret_env)
    if args.session_id:
        docker_options["session_label"] = args.session_id
    executors = {
        "wasmtime": lambda ws, req: WasmtimeExecutor(ws),
        "docker": lambda ws, req, options=docker_options: DockerExecutor(
            ws, req, **options
        ),
    }
    if os.environ.get("ODESSUS_DOCKER_SANDBOX") == "1":
        # Explicit opt-in: sbx policy is global to the host, so Odessus never
        # routes to it merely because the CLI happens to be installed.
        sbx_mode = DockerSandboxMode(getattr(args, "sbx_mode", "direct_mount"))
        harness_name = getattr(args, "harness", None)
        executors["docker_sandbox"] = lambda ws, req, options=docker_options, m=sbx_mode, h=harness_name: (
            DockerSandboxExecutor(
                ws,
                req,
                allowlist=options.get("allowlist"),
                env=options.get("env"),
                mode=m,
                session_id=args.session_id,
                harness_name=h,
            )
        )
    if apple_report.executor_available and apple_config is not None:
        executors["apple_virtualization"] = lambda ws, req: AppleVirtualizationExecutor(
            ws,
            req,
            apple_config,
        )

    runner = SessionRunner(
        sessions_root=args.sessions_root,
        executors=executors,
        approval_granted=args.approve_high,
        redact_secrets=tuple(secret_env.values()),
    )
    outcome = runner.run(
        args.repository, requirements, request=request, session_id=args.session_id
    )

    if args.json:
        _print_json(_outcome_document(outcome))
    else:
        print(f"tier: {outcome.decision.selected_tier.value}")
        print(f"status: {outcome.result.status}")
        if outcome.result.value is not None:
            print(f"value: {outcome.result.value}")
        if outcome.result.error:
            print(f"error: {outcome.result.error}")

    return _exit_code_for_status(outcome.result.status)


def _agent_profile_document(profile: AgentCliProfile) -> dict[str, object]:
    return {
        "id": str(profile.id),
        "name": profile.display_name,
        "executable": str(profile.executable),
        "readiness": profile.readiness.value,
        "version_argv": list(profile.version_argv),
        "launch_argv_template": list(profile.launch_argv_template),
    }


def _print_agent_document(args, document: dict[str, object]) -> None:
    if args.json:
        _print_json(document)
        return

    print(f"status: {document.get('status', 'unknown')}")
    reason = document.get("reason")
    if reason:
        print(f"reason: {reason}")
    profile = document.get("profile")
    if isinstance(profile, dict):
        print(f"agent: {profile.get('name')} ({profile.get('executable')})")
    session = document.get("session")
    if isinstance(session, dict):
        print(f"session: {session.get('id')}")
    evidence = document.get("evidence")
    if isinstance(evidence, dict):
        print(f"evidence: {evidence.get('session_directory')}")


def run_agent_discover(args) -> int:
    service = ProfileService()
    try:
        discovered = service.discover(args.custom_executable)
    except (OSError, ValueError) as error:
        raise TaskValidationError(f"agent discovery failed: {error}") from error

    profiles = [service.draft(item) for item in discovered]
    document = {
        "status": "ready",
        "profiles": [_agent_profile_document(profile) for profile in profiles],
    }
    if args.json:
        _print_json(document)
    else:
        for profile in profiles:
            print(
                f"{profile.display_name}: {profile.executable} "
                f"({' '.join(profile.launch_argv_template)})"
            )
    return EXIT_OK


def _agent_profile_from_args(args, service: ProfileService) -> AgentCliProfile:
    if args.agent is not None:
        requested = args.agent.lower()
        discovered = next(
            (item for item in service.discover() if item.name.lower() == requested),
            None,
        )
        if discovered is None:
            raise TaskValidationError(f"agent executable not found on PATH: {args.agent}")
    else:
        executable = args.executable.expanduser().resolve()
        try:
            discovered = next(
                item
                for item in service.discover(args.executable)
                if item.executable == executable
            )
        except (OSError, ValueError, StopIteration) as error:
            raise TaskValidationError(
                f"custom agent executable is not runnable: {args.executable}"
            ) from error

    profile = service.draft(discovered)
    if args.version_args is not None:
        profile = replace(profile, version_argv=tuple(args.version_args))
    if args.launch_args is not None:
        profile = replace(profile, launch_argv_template=tuple(args.launch_args))
    elif args.executable is not None and profile.launch_argv_template == ("{prompt}",):
        raise TaskValidationError(
            "custom agent requires --launch-arg={prompt} and a headless launch template"
        )

    if "{prompt}" not in profile.launch_argv_template:
        raise TaskValidationError("launch argv must include the {prompt} placeholder")
    try:
        profile.validate()
    except ValueError as error:
        raise TaskValidationError(f"invalid agent launch profile: {error}") from error
    return profile


def _agent_session_document(
    profile: AgentCliProfile,
    session: ManagedSession,
    decision: dict[str, object] | None,
) -> dict[str, object]:
    session_directory = session.evidence_directory.parent
    document: dict[str, object] = {
        "status": session.state.value,
        "session_id": str(session.id),
        "profile": _agent_profile_document(profile),
        "repository": str(session.repository),
        "execution_mode": session.execution_mode.value,
        "isolation_mode": session.isolation_mode.value,
        "session": {
            "id": str(session.id),
            "state": session.state.value,
            "process_id": session.process_id,
        },
        "evidence": {
            "session_directory": str(session_directory),
            "events": str(session_directory / "events.jsonl"),
            "stdout": str(session.evidence_directory / "stdout.txt"),
            "stderr": str(session.evidence_directory / "stderr.txt"),
            "result": str(session.evidence_directory / "result.json"),
        },
    }
    if decision is not None:
        document["decision"] = decision
    try:
        result = json.loads(
            (session.evidence_directory / "result.json").read_text(
                encoding="utf-8"
            )
        )
    except (OSError, TypeError, ValueError):
        result = None
    if isinstance(result, dict):
        document["result"] = result
    return document


def _stream_agent_output(page, *, json_mode: bool) -> None:
    stdout = sys.stderr if json_mode else sys.stdout
    if page.stdout:
        print(page.stdout, file=stdout, end="", flush=True)
    if page.stderr:
        print(page.stderr, file=sys.stderr, end="", flush=True)


def _agent_exit_code(state: ManagedSessionState) -> int:
    if state == ManagedSessionState.COMPLETED:
        return EXIT_OK
    if state in {ManagedSessionState.CANCELLED, ManagedSessionState.EXPIRED}:
        return EXIT_BLOCKED
    return EXIT_FAILED


def run_agent(args) -> int:
    if not args.prompt.strip():
        raise TaskValidationError("prompt must not be blank")
    if args.timeout <= 0:
        raise TaskValidationError("timeout must be positive")
    if args.poll_ms <= 0:
        raise TaskValidationError("poll-ms must be positive")

    service = ProfileService()
    profile = _agent_profile_from_args(args, service)
    if not args.confirm_trusted_host:
        document = {
            "status": "blocked",
            "reason": "trusted-host launch acknowledgement required",
            "profile": _agent_profile_document(profile),
        }
        _print_agent_document(args, document)
        return EXIT_BLOCKED

    probed = service.probe(profile)
    if probed.readiness != AgentProfileReadiness.EXECUTABLE_READY:
        document = {
            "status": "blocked",
            "reason": "agent executable version probe failed",
            "profile": _agent_profile_document(probed),
        }
        _print_agent_document(args, document)
        return EXIT_BLOCKED

    profile = service.connect(probed, operator_confirmation=True)
    store = default_store()
    try:
        schema = store.initialize()
    except Exception:
        schema = None
    if schema is None or not schema.available:
        document = {
            "status": "unavailable",
            "reason": (
                getattr(schema, "reason", None)
                or "PostgreSQL control store is unavailable"
            ),
        }
        _print_agent_document(args, document)
        return EXIT_BLOCKED

    saved = store.save_agent_profile(profile)
    if not saved.available or saved.profile is None:
        document = {
            "status": "unavailable",
            "reason": saved.reason or "agent profile could not be saved",
        }
        _print_agent_document(args, document)
        return EXIT_BLOCKED

    control_plane = ControlPlane(
        store=store,
        sessions_root=args.sessions_root,
        profile_service=service,
    )
    launched = None
    try:
        launched = control_plane.launch_session(
            LaunchRequest(
                profile_id=profile.id,
                repository=args.repository,
                prompt=args.prompt,
                requirements=TaskRequirements(
                    network=NetworkAccess.HOST_DEFAULT,
                    agent_cli=True,
                ),
                timeout_seconds=args.timeout,
            ),
            trusted_host_confirmation=args.confirm_trusted_host,
        )
        if launched.status != "running" or launched.session is None:
            document = {
                "status": launched.status,
                "reason": launched.reason or "agent session was not started",
                "profile": _agent_profile_document(profile),
            }
            if launched.decision is not None:
                document["decision"] = _decision_document(launched.decision)
            if launched.session is not None:
                document["session_id"] = str(launched.session.id)
            _print_agent_document(args, document)
            return EXIT_BLOCKED if launched.status in {"blocked", "unavailable"} else EXIT_FAILED

        cursor = OutputCursor()
        while True:
            page = control_plane.read_session_output(
                launched.session.id,
                cursor,
            )
            _stream_agent_output(page, json_mode=args.json)
            cursor = page.cursor
            if page.complete:
                break
            time.sleep(args.poll_ms / 1000)

        final_session = next(
            (
                session
                for session in control_plane.list_sessions()
                if session.id == launched.session.id
            ),
            launched.session,
        )
        document = _agent_session_document(
            profile,
            final_session,
            _decision_document(launched.decision) if launched.decision else None,
        )
        _print_agent_document(args, document)
        return _agent_exit_code(final_session.state)
    except KeyboardInterrupt:
        if launched is not None and launched.session is not None:
            try:
                control_plane.cancel_session(
                    launched.session.id,
                    "operator interrupted CLI session",
                )
            except (ControlPlaneUnavailable, ValueError):
                pass
        document = {
            "status": "cancelled",
            "reason": "operator interrupted CLI session",
            "profile": _agent_profile_document(profile),
        }
        _print_agent_document(args, document)
        return EXIT_BLOCKED
    except (ControlPlaneUnavailable, OSError, ValueError) as error:
        document = {
            "status": "failed",
            "reason": f"agent session supervision failed: {error}",
            "profile": _agent_profile_document(profile),
        }
        _print_agent_document(args, document)
        return EXIT_FAILED
    finally:
        control_plane.shutdown()


def run_schema(args) -> int:
    _print_json(TASK_SCHEMA)
    return EXIT_OK


def run_apple_virtualization_doctor(args) -> int:
    environment = os.environ.copy()
    for name, argument in (
        ("executor", args.executor),
        ("kernel", args.kernel),
        ("rootfs", args.rootfs),
    ):
        if argument is not None:
            environment[APPLE_VIRTUALIZATION_ENV[name]] = str(argument)
    config, config_issues = load_apple_virtualization_config(environment)
    report = apple_virtualization_doctor(
        config=config,
        config_issues=config_issues,
    )
    host_report = host_backend(apple_report=report)
    document = {
        "host_capable": report.host_capable,
        "executor_available": report.executor_available,
        "architecture": report.architecture,
        "issues": list(report.issues),
        "host_backend": _host_backend_document(host_report),
    }
    if args.json:
        _print_json(document)
    else:
        state = "ready" if report.executor_available else "unavailable"
        print(f"Apple Virtualization executor is {state}")
        for issue in report.issues:
            print(f"- {issue}")
    return EXIT_OK if report.executor_available else EXIT_BLOCKED


def run_tui(args) -> int:
    bun = shutil.which("bun")
    tui_directory = Path(__file__).resolve().parents[2] / "apps" / "tui"
    if bun is None:
        print("Bun is required to launch the OpenTUI interface", file=sys.stderr)
        return EXIT_BLOCKED
    if not tui_directory.is_dir():
        print("OpenTUI package is unavailable", file=sys.stderr)
        return EXIT_BLOCKED

    startup = prepare_local_backends(
        auto_start=args.auto_start_backends,
    )
    for issue in startup.issues:
        print(f"local backend: {issue}", file=sys.stderr)
    if startup.orbstack_started:
        print("local backend: OrbStack started", file=sys.stderr)

    environment = os.environ.copy()
    environment.setdefault("ODESSUS_REPOSITORY", str(Path.cwd().resolve()))
    adapter = shutil.which("odessus")
    if adapter is not None:
        environment.setdefault("ODESSUS_TUI_ADAPTER", adapter)
    try:
        completed = subprocess.run(
            [bun, "run", "start"],
            cwd=tui_directory,
            env=environment,
            check=False,
        )
    except OSError:
        print("OpenTUI could not be started", file=sys.stderr)
        return EXIT_BLOCKED
    return completed.returncode


def run_tui_adapter(args) -> int:
    return serve_stdio()


def run_backends_doctor(args) -> int:
    report = prepare_local_backends(auto_start=args.auto_start)
    document = report.document()
    if args.json:
        _print_json(document)
    else:
        state = "ready" if report.ready else "unavailable"
        print(f"Local backends are {state}")
        for issue in report.issues:
            print(f"- {issue}")
        for issue in report.host_backend.issues:
            print(f"- {issue}")
    return EXIT_OK if report.ready else EXIT_BLOCKED


def run_docker_pin(args) -> int:
    report = docker_doctor()
    runtime = report.kind.value if report.kind is not None else None
    if not report.available:
        error = "; ".join(report.issues) or "no local Docker-compatible daemon"
        document = {"status": "blocked", "error": error, "runtime": runtime}
        if args.json:
            _print_json(document)
        else:
            print(f"Docker image pinning is unavailable: {error}")
        return EXIT_BLOCKED

    try:
        image = resolve_docker_image(
            args.image,
            docker_prefix=report.docker_prefix or ("docker",),
        )
    except DockerImageError as error:
        document = {"status": "blocked", "error": str(error), "runtime": runtime}
        if args.json:
            _print_json(document)
        else:
            print(f"Docker image pinning is unavailable: {error}")
        return EXIT_BLOCKED

    document = {
        "status": "ready",
        "runtime": runtime,
        "image": image.reference,
        "repository": image.repository,
        "digest": image.digest,
    }
    if args.json:
        _print_json(document)
    else:
        print(f"image: {image.reference}")
        print(f"runtime: {runtime or 'unknown'}")
    return EXIT_OK


def run_sandbox_doctor(args) -> int:
    report = sbx_doctor()

    if args.json:
        _print_json(
            {
                "available": report.available,
                "isolation": "docker_sandbox",
                "issues": list(report.issues),
            }
        )
    elif report.available:
        print("Docker Sandboxes (sbx) is ready")
    else:
        print("Docker Sandboxes (sbx) is unavailable")
        for issue in report.issues:
            print(f"- {issue}")

    return EXIT_OK if report.available else EXIT_BLOCKED


def run_docker_doctor(args) -> int:
    report = docker_doctor()

    if args.json:
        runtime = getattr(report, "kind", None)
        _print_json(
            {
                "available": report.available,
                "runtime": runtime.value if runtime is not None else None,
                "issues": list(report.issues),
            }
        )
    elif report.available:
        print("Docker is ready")
    else:
        print("Docker is unavailable")
        for issue in report.issues:
            print(f"- {issue}")

    return EXIT_OK if report.available else EXIT_BLOCKED


def run_doctor(args) -> int:
    from odessus.doctor import ready, run_checks

    results = run_checks()
    if args.json:
        _print_json({"ready": ready(results), "checks": [r.document() for r in results]})
    else:
        marks = {"ok": "✓", "warn": "!", "fail": "✗"}
        for result in results:
            suffix = "" if result.required else " (optional)"
            print(f"{marks[result.status]} {result.name}{suffix}: {result.detail}")
            if result.fix and result.status != "ok":
                print(f"    fix: {result.fix}")
        print("ready" if ready(results) else "not ready: fix the ✗ items above")
    return EXIT_OK if ready(results) else EXIT_BLOCKED


def run_evidence_verify(args) -> int:
    from odessus.evidence import verify_evidence

    directory = args.path.expanduser()
    if (directory / "evidence" / "events.jsonl").exists():
        directory = directory / "evidence"
    report = verify_evidence(directory)
    if args.json:
        _print_json(report)
    else:
        state = "intact" if report["valid"] else "NOT intact"
        print(f"Evidence {state}: {report['events']} events, {report.get('artifacts', 0)} artifacts")
        if report["head"]:
            print(f"chain head {report['head']}")
        for problem in report["problems"]:
            print(f"- {problem}")
    return EXIT_OK if report["valid"] else EXIT_FAILED


def run_tree_trace_error(args) -> int:
    from odessus.session_memory import SessionMemory, load_tree_snapshot

    workspace_arg = getattr(args, "workspace_flag", None) or args.workspace
    workspace = Path(workspace_arg).expanduser().resolve()
    memory = SessionMemory.load(workspace)
    if memory is None:
        if args.json:
            _print_json({"error": f"no session memory found in {workspace}", "has_error": False})
        else:
            print(f"No session memory found in {workspace}", file=sys.stderr)
        return EXIT_FAILED

    prov = memory.error_provenance
    if not prov or not prov.has_error:
        if args.json:
            _print_json({"has_error": False, "session_id": memory.session_id})
        else:
            print(f"No error provenance recorded in active session ({memory.session_id}).")
        return EXIT_OK

    harness = None
    if prov.failed_stage is not None:
        for s in memory.stage_history:
            if s.index == prov.failed_stage:
                harness = s.profile_name
                break

    culprit_paths = list(prov.culprit_paths)
    culprit_chunks = list(prov.culprit_chunk_hashes)

    if not culprit_chunks and culprit_paths:
        tree = load_tree_snapshot(workspace, memory.merkle_root)
        if tree is not None:
            culprit_chunks = list(tree.trace_error(tuple(culprit_paths)))

    doc = {
        "has_error": True,
        "session_id": memory.session_id,
        "failed_stage": prov.failed_stage,
        "harness": harness,
        "exit_code": prov.exit_code,
        "culprit_paths": culprit_paths,
        "culprit_chunk_hashes": culprit_chunks,
        "error_excerpt": prov.error_excerpt,
    }

    if args.json:
        _print_json(doc)
    else:
        print(f"Error trace for session {memory.session_id}:")
        print(
            f"  Failed stage: {prov.failed_stage} (harness: {harness or 'unknown'}, exit code: {prov.exit_code})"
        )
        paths_str = ", ".join(culprit_paths) if culprit_paths else "none"
        print(f"  Culprit paths: {paths_str}")
        chunks_str = ", ".join(culprit_chunks) if culprit_chunks else "none"
        print(f"  Culprit chunks: {chunks_str}")
        if prov.error_excerpt:
            print(f"  Error excerpt:\n    {prov.error_excerpt}")

    return EXIT_OK


def run_tree_rollback(args) -> int:
    from odessus.merkle import MerkleTree
    from odessus.session_memory import SessionMemory, load_tree_snapshot, save_tree_snapshot

    workspace = args.workspace.expanduser().resolve()
    root_hash = args.root_hash.strip()
    relative_path = args.relative_path

    tree = load_tree_snapshot(workspace, root_hash)
    if tree is None:
        msg = f"tree snapshot not found for root: {root_hash}"
        if args.json:
            _print_json({"error": msg, "status": "error", "root_hash": root_hash})
        else:
            print(f"Error: {msg}", file=sys.stderr)
        return EXIT_FAILED

    try:
        tree.rollback(workspace, relative_path)
    except Exception as err:
        if args.json:
            _print_json({"error": str(err), "status": "error", "root_hash": root_hash})
        else:
            print(f"Rollback failed: {err}", file=sys.stderr)
        return EXIT_FAILED

    actual_tree = MerkleTree.build(workspace)
    if actual_tree.root_hash != root_hash:
        save_tree_snapshot(workspace, actual_tree)

    memory = SessionMemory.load(workspace)
    if memory is not None:
        memory.merkle_root = actual_tree.root_hash
        if relative_path is None or relative_path.strip() in ("", ".", "/"):
            memory.clear_error()
        elif memory.error_provenance.has_error and memory.error_provenance.culprit_paths:
            norm_rel = os.path.normpath(relative_path.strip()).lstrip("/")
            prefix = f"{norm_rel}/"
            if all(
                p == norm_rel or p.startswith(prefix)
                for p in memory.error_provenance.culprit_paths
            ):
                memory.clear_error()
        memory.save(workspace)

    if args.json:
        _print_json({
            "status": "ok",
            "root_hash": root_hash,
            "actual_root_hash": actual_tree.root_hash,
            "relative_path": relative_path,
        })
    else:
        path_suffix = f" (path: {relative_path})" if relative_path else ""
        print(f"Rolled back workspace to {root_hash}{path_suffix}")

    return EXIT_OK


HANDLERS = {
    ("doctor",): run_doctor,
    ("evidence", "verify"): run_evidence_verify,
    ("tree", "trace-error"): run_tree_trace_error,
    ("tree", "rollback"): run_tree_rollback,
    ("profile",): run_profile,
    ("decide",): run_decide,
    ("wasm", "probe"): run_wasm_probe,
    ("run",): run_task,
    ("agent", "discover"): run_agent_discover,
    ("agent", "run"): run_agent,
    ("schema",): run_schema,
    ("microvm", "doctor"): run_microvm_doctor,
    ("microvm", "boot"): run_microvm_boot,
    ("docker", "doctor"): run_docker_doctor,
    ("docker", "pin"): run_docker_pin,
    ("sandbox", "doctor"): run_sandbox_doctor,
    ("backends", "doctor"): run_backends_doctor,
    ("virtualization", "doctor"): run_apple_virtualization_doctor,
    ("tui",): run_tui,
    ("tui-adapter",): run_tui_adapter,
}


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    command_key = (args.command,) + (
        (args.microvm_command,) if args.command == "microvm" else ()
    ) + ((args.wasm_command,) if args.command == "wasm" else ()) + (
        ((args.agent_command,) if args.command == "agent" else ())
    ) + (
        (args.docker_command,) if args.command == "docker" else ()
    ) + (
        (args.sandbox_command,) if args.command == "sandbox" else ()
    ) + (
        (args.virtualization_command,)
        if args.command == "virtualization"
        else ()
    ) + (
        (args.backends_command,)
        if args.command == "backends"
        else ()
    ) + (
        (args.evidence_command,)
        if args.command == "evidence"
        else ()
    ) + (
        (args.tree_command,)
        if args.command == "tree"
        else ()
    )

    handler = HANDLERS.get(command_key)
    if handler is None:
        raise AssertionError("unreachable command state")

    try:
        return handler(args)
    except TaskValidationError as error:
        _print_json(
            {
                "error": {
                    "code": "invalid_task",
                    "details": [str(error)],
                }
            }
        )
        print(f"invalid task request: {error}", file=sys.stderr)
        return EXIT_FAILED
    except SecretsError as error:
        _print_json(
            {
                "error": {
                    "code": "secrets_error",
                    "details": [str(error)],
                }
            }
        )
        print(f"secrets error: {error}", file=sys.stderr)
        return EXIT_FAILED
