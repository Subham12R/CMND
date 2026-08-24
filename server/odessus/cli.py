from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Sequence

from odessus.agent_schema import TASK_SCHEMA
from odessus.docker_executor import DockerExecutor, docker_doctor
from odessus.evidence import EvidenceWriter, _json_default
from odessus.firecracker_executor import FirecrackerExecutor
from odessus.microvm import FirecrackerConfig, doctor, doctor_host
from odessus.models import ExecutionRequest, ExecutionTier, OperationKind
from odessus.policy import decide
from odessus.profile import profile_repository
from odessus.session import SessionOutcome, SessionRunner
from odessus.secrets import SecretsError, load_secrets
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
    run_parser.add_argument("guest_argv", nargs=argparse.REMAINDER)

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

    return parser


def _dumps(value: object) -> str:
    return json.dumps(value, default=_json_default, indent=2)


def _print_json(value: object) -> None:
    print(_dumps(value))


def _decision_document(decision) -> dict[str, object]:
    return {
        "selected_tier": decision.selected_tier,
        "selected_backend": decision.selected_backend,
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


def run_microvm_doctor(args) -> int:
    provided = (
        args.binary is not None,
        args.kernel is not None,
        args.rootfs is not None,
    )

    if all(provided):
        report = doctor(
            FirecrackerConfig(
                binary=args.binary,
                kernel=args.kernel,
                rootfs=args.rootfs,
            ),
            kvm_path=args.kvm_path,
        )
        issues = list(report.issues)
        available = report.available
    else:
        # Host-first diagnosis: the Linux/KVM verdict needs no asset paths.
        host_report = doctor_host(kvm_path=args.kvm_path)
        asset_names = ("binary", "kernel", "rootfs")
        missing = [
            f"asset not provided: --{name}"
            for name, given in zip(asset_names, provided)
            if not given
        ]
        issues = list(host_report.issues) + missing
        available = False

    if args.json:
        _print_json({"available": available, "issues": issues})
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

    runner = SessionRunner(
        sessions_root=args.sessions_root,
        executors={
            "wasmtime": lambda ws, req: WasmtimeExecutor(ws),
            "docker": lambda ws, req, env=secret_env: DockerExecutor(
                ws, req, env=env
            ),
        },
        approval_granted=args.approve_high,
        redact_secrets=tuple(secret_env.values()),
    )
    outcome = runner.run(args.repository, requirements, request=request)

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


def run_schema(args) -> int:
    _print_json(TASK_SCHEMA)
    return EXIT_OK


def run_docker_doctor(args) -> int:
    report = docker_doctor()

    if args.json:
        _print_json({"available": report.available, "issues": list(report.issues)})
    elif report.available:
        print("Docker is ready")
    else:
        print("Docker is unavailable")
        for issue in report.issues:
            print(f"- {issue}")

    return EXIT_OK if report.available else EXIT_BLOCKED


HANDLERS = {
    ("profile",): run_profile,
    ("decide",): run_decide,
    ("wasm", "probe"): run_wasm_probe,
    ("run",): run_task,
    ("schema",): run_schema,
    ("microvm", "doctor"): run_microvm_doctor,
    ("microvm", "boot"): run_microvm_boot,
    ("docker", "doctor"): run_docker_doctor,
}


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    command_key = (args.command,) + (
        (args.microvm_command,) if args.command == "microvm" else ()
    ) + ((args.wasm_command,) if args.command == "wasm" else ()) + (
        (args.docker_command,) if args.command == "docker" else ()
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
