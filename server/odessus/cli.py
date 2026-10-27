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


EXIT_OK = 0
EXIT_BLOCKED = 2
EXIT_FAILED = 3

# Docker and the Apple VM are retained but deferred: agents run on the host
# under their own sign-ins, so these backends are routable only on request.
DEFERRED_BACKENDS_ENV = "ODESSUS_ENABLE_DEFERRED_BACKENDS"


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

    run_parser = commands.add_parser("run")
    run_parser.add_argument("--repository", type=Path, required=True)
    run_parser.add_argument("--task", type=Path, required=True)
    run_parser.add_argument(
        "--path",
        default="package.json",
        help="file inspected when no command is given",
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
        "--enable-deferred-backends",
        action="store_true",
        help=(
            "allow the deferred Docker and Apple VM backends "
            f"(or set {DEFERRED_BACKENDS_ENV}=1)"
        ),
    )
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
    commands.add_parser(
        "tui-adapter",
        help=argparse.SUPPRESS,
    )

    daemon = commands.add_parser("daemon", help="run or query the odessusd control-plane daemon")
    daemon_sub = daemon.add_subparsers(dest="daemon_command", required=True)
    daemon_serve = daemon_sub.add_parser("serve", help="run odessusd in the foreground")
    daemon_status = daemon_sub.add_parser("status", help="ping the daemon and summarize its state")
    daemon_secret = daemon_sub.add_parser(
        "secret", help="store or remove a daemon secret (macOS Keychain by default)"
    )
    daemon_secret.add_argument("secret_action", choices=["set", "delete", "status"])
    daemon_secret.add_argument("name", help="secret name, e.g. github-token")
    daemon_install = daemon_sub.add_parser(
        "install", help="register odessusd as a LaunchAgent that starts at login"
    )
    daemon_install.add_argument(
        "--wait", type=float, default=10.0, help="seconds to wait for the daemon to answer (0: don't wait)"
    )
    daemon_uninstall = daemon_sub.add_parser(
        "uninstall", help="stop odessusd and remove its LaunchAgent (state is kept)"
    )
    for daemon_parser in (daemon_serve, daemon_status, daemon_secret, daemon_install):
        daemon_parser.add_argument("--state-dir", type=Path, default=Path.home() / ".odessus")
    for daemon_parser in (daemon_serve, daemon_status, daemon_install):
        daemon_parser.add_argument("--socket", type=Path, default=None)
    for daemon_parser in (daemon_serve, daemon_secret, daemon_install):
        daemon_parser.add_argument(
            "--secret-store",
            choices=["keychain", "file"],
            default=None,
            help="where secrets live (default: keychain on macOS, or $ODESSUS_SECRET_STORE)",
        )
    for daemon_parser in (daemon_status, daemon_secret, daemon_install, daemon_uninstall):
        daemon_parser.add_argument("--json", action="store_true")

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

    deferred_enabled = (
        args.enable_deferred_backends
        or os.environ.get(DEFERRED_BACKENDS_ENV) == "1"
    )
    executors = {}
    if deferred_enabled:
        apple_config, apple_config_issues = load_apple_virtualization_config()
        apple_report = apple_virtualization_doctor(
            config=apple_config,
            config_issues=apple_config_issues,
        )
        docker_options = _docker_options(args, secret_env)
        executors["docker"] = lambda ws, req, options=docker_options: DockerExecutor(
            ws, req, **options
        )
        if apple_report.executor_available and apple_config is not None:
            executors["apple_virtualization"] = (
                lambda ws, req: AppleVirtualizationExecutor(ws, req, apple_config)
            )

    runner = SessionRunner(
        sessions_root=args.sessions_root,
        executors=executors,
        approval_granted=args.approve_high,
        redact_secrets=tuple(secret_env.values()),
    )
    outcome = runner.run(args.repository, requirements, request=request)
    if not deferred_enabled and outcome.result.status == "blocked":
        print(
            "odessus: Docker and Apple VM backends are deferred; pass "
            "--enable-deferred-backends to route to them",
            file=sys.stderr,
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
    tui_directory = Path(__file__).resolve().parents[2] / "tui"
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


def run_daemon_serve(args) -> int:
    from odessus.daemon.main import run_from_cli

    return run_from_cli(args.state_dir, args.socket, args.secret_store)


def run_daemon_secret(args) -> int:
    """Secret values are read from stdin, never argv, and never printed."""
    from odessus.daemon.auth import OPERATOR_KEY_NAME
    from odessus.daemon.secret_store import SecretStoreError, default_secret_store

    try:
        store = default_secret_store(args.state_dir.expanduser(), args.secret_store)
        if args.secret_action != "status" and args.name == OPERATOR_KEY_NAME:
            raise SecretStoreError("the operator key is managed by the daemon")
        if args.secret_action == "set":
            if sys.stdin.isatty():
                import getpass

                value = getpass.getpass(f"{args.name}: ")
            else:
                value = sys.stdin.read().strip()
            store.set(args.name, value)
            document = {"status": "stored", "name": args.name, "store": store.kind}
        elif args.secret_action == "delete":
            removed = store.delete(args.name)
            document = {"status": "deleted" if removed else "absent", "name": args.name, "store": store.kind}
        else:
            present = store.get(args.name) is not None
            document = {"status": "present" if present else "absent", "name": args.name, "store": store.kind}
    except SecretStoreError as error:
        document = {"status": "error", "name": args.name, "reason": str(error)}
        _print_json(document) if args.json else print(f"error: {error}", file=sys.stderr)
        return EXIT_BLOCKED
    _print_json(document) if args.json else print(f"{args.name}: {document['status']} ({document['store']})")
    return EXIT_OK


def _launch_agent_status() -> dict | None:
    if sys.platform != "darwin":
        return None
    from odessus.daemon.launchd import LaunchAgentManager, LaunchdError

    try:
        return LaunchAgentManager().status().as_dict()
    except LaunchdError as error:
        return {"error": str(error)}


def _describe_launch_agent(launchd: dict | None) -> str:
    if launchd is None or "error" in launchd:
        return "LaunchAgent: unknown"
    if not launchd["installed"]:
        return "LaunchAgent: not installed"
    if not launchd["loaded"]:
        return "LaunchAgent: installed, not loaded"
    last = f"killed by {launchd['last_signal']}" if launchd.get("last_signal") else f"last exit {launchd['last_exit_code']}"
    return f"LaunchAgent: {launchd['state']} (pid {launchd['pid']}, {last})"


def _wait_for_daemon(socket_path: Path, seconds: float) -> bool:
    from odessus.daemon.client import DaemonClient

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with DaemonClient(socket_path, timeout=2.0) as client:
                client.request("ping")
            return True
        except (OSError, TimeoutError):
            time.sleep(0.2)
    return False


def run_daemon_install(args) -> int:
    from odessus.daemon.launchd import LaunchAgentManager, LaunchdError, launch_agent_plist
    from odessus.daemon.main import default_socket_path

    if sys.platform != "darwin":
        document = {"status": "unsupported", "reason": "LaunchAgents need macOS"}
        _print_json(document) if args.json else print(document["reason"], file=sys.stderr)
        return EXIT_BLOCKED
    state_dir = args.state_dir.expanduser()
    plist = launch_agent_plist(state_dir=state_dir, socket_path=args.socket, secret_store=args.secret_store)
    try:
        status = LaunchAgentManager().install(plist)
    except LaunchdError as error:
        document = {"status": "error", "reason": str(error)}
        _print_json(document) if args.json else print(f"error: {error}", file=sys.stderr)
        return EXIT_BLOCKED
    socket_path = args.socket or default_socket_path(state_dir.resolve())
    answering = _wait_for_daemon(socket_path, args.wait) if args.wait > 0 else None
    document = {
        "status": "installed",
        "launchd": status.as_dict(),
        "socket": str(socket_path),
        "answering": answering,
        "log": plist["StandardErrorPath"],
    }
    if args.json:
        _print_json(document)
    else:
        print(f"installed {status.plist}")
        print(_describe_launch_agent(document["launchd"]))
        if answering is False:
            print(f"odessusd did not answer within {args.wait:g}s; see {document['log']}")
    return EXIT_BLOCKED if answering is False else EXIT_OK


def run_daemon_uninstall(args) -> int:
    from odessus.daemon.launchd import LaunchAgentManager, LaunchdError

    if sys.platform != "darwin":
        document = {"status": "unsupported", "reason": "LaunchAgents need macOS"}
        _print_json(document) if args.json else print(document["reason"], file=sys.stderr)
        return EXIT_BLOCKED
    try:
        result = LaunchAgentManager().uninstall()
    except LaunchdError as error:
        document = {"status": "error", "reason": str(error)}
        _print_json(document) if args.json else print(f"error: {error}", file=sys.stderr)
        return EXIT_BLOCKED
    document = {"status": "uninstalled" if any(result.values()) else "absent", **result}
    if args.json:
        _print_json(document)
    else:
        print("odessusd LaunchAgent removed (state kept)" if any(result.values()) else "no LaunchAgent was installed")
    return EXIT_OK


def run_daemon_status(args) -> int:
    from odessus.daemon.client import DaemonClient
    from odessus.daemon.main import default_socket_path

    socket_path = args.socket or default_socket_path(args.state_dir.expanduser())
    launchd = _launch_agent_status()
    try:
        with DaemonClient(socket_path, timeout=5.0) as client:
            ping = client.request("ping")
            snapshot = client.request("snapshot")
    except (OSError, TimeoutError) as error:
        document = {"status": "unavailable", "socket": str(socket_path), "reason": type(error).__name__}
        if launchd is not None:
            document["launchd"] = launchd
        if args.json:
            _print_json(document)
        else:
            print(f"odessusd is not reachable at {socket_path}")
            if launchd is not None:
                print(_describe_launch_agent(launchd))
        return EXIT_BLOCKED
    runs = snapshot["projections"].get("run", {}).values()
    document = {
        "status": "running",
        "socket": str(socket_path),
        "protocol_version": ping["protocol_version"],
        "last_sequence": snapshot["snapshot_sequence"],
        "counts": {kind: len(docs) for kind, docs in snapshot["projections"].items()},
        "active_runs": sum(1 for run in runs if run["status"] in {"queued", "starting", "running", "waiting"}),
    }
    if launchd is not None:
        document["launchd"] = launchd
    if args.json:
        _print_json(document)
    else:
        print(f"odessusd running at {socket_path} (sequence {document['last_sequence']}, active runs {document['active_runs']})")
        if launchd is not None:
            print(_describe_launch_agent(launchd))
    return EXIT_OK


HANDLERS = {
    ("profile",): run_profile,
    ("decide",): run_decide,
    ("run",): run_task,
    ("agent", "discover"): run_agent_discover,
    ("agent", "run"): run_agent,
    ("schema",): run_schema,
    ("microvm", "doctor"): run_microvm_doctor,
    ("microvm", "boot"): run_microvm_boot,
    ("docker", "doctor"): run_docker_doctor,
    ("docker", "pin"): run_docker_pin,
    ("backends", "doctor"): run_backends_doctor,
    ("virtualization", "doctor"): run_apple_virtualization_doctor,
    ("tui",): run_tui,
    ("tui-adapter",): run_tui_adapter,
    ("daemon", "serve"): run_daemon_serve,
    ("daemon", "status"): run_daemon_status,
    ("daemon", "secret"): run_daemon_secret,
    ("daemon", "install"): run_daemon_install,
    ("daemon", "uninstall"): run_daemon_uninstall,
}


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    command_key = (args.command,) + (
        (args.microvm_command,) if args.command == "microvm" else ()
    ) + (
        ((args.agent_command,) if args.command == "agent" else ())
    ) + (
        (args.docker_command,) if args.command == "docker" else ()
    ) + (
        (args.virtualization_command,)
        if args.command == "virtualization"
        else ()
    ) + (
        (args.backends_command,)
        if args.command == "backends"
        else ()
    ) + (
        (args.daemon_command,) if args.command == "daemon" else ()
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
