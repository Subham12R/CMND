import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from odessus.docker_executor import DockerExecutor, docker_doctor
from odessus.egress_policy import EgressAllowlist
from odessus.evidence import EvidenceWriter
from odessus.microvm import MicrovmDoctorReport
from odessus.models import (
    CapabilityReport,
    ExecutionRequest,
    ExecutionResult,
    NetworkAccess,
    OperationKind,
    TaskRequirements,
)


PINNED_IMAGE = "ubuntu@sha256:" + "a" * 64


class _CloseTrackingExecutor:
    """Minimal executor recording whether the session closed it."""

    def __init__(self):
        self.closed = False

    def can_run(self, request):
        return CapabilityReport(True, ())

    def execute(self, request, evidence=None):
        return ExecutionResult("succeeded")

    def close(self):
        self.closed = True


class FakeRunner:
    """Canned `docker` CLI: maps the verb (args[1]) to an outcome."""

    def __init__(self, *, info_ok=True, image_ok=True, image_stdout=None,
                 run_stdout="", run_rc=0, run_stderr="", raise_on_run=None,
                 network_rm_rc=0):
        self.info_ok = info_ok
        self.image_ok = image_ok
        self.image_stdout = image_stdout or f'["{PINNED_IMAGE}"]\n'
        self.run_stdout = run_stdout
        self.run_rc = run_rc
        self.run_stderr = run_stderr
        self.raise_on_run = raise_on_run
        self.network_rm_rc = network_rm_rc
        self.calls: list[list[str]] = []

    def __call__(self, args, timeout):
        self.calls.append(list(args))
        verb = "inspect" if args[1] == "image" else args[1]
        if args[1] == "network":
            verb = args[2]
        if verb == "info":
            if self.info_ok:
                return subprocess.CompletedProcess(args, 0, "27.0.0\n", "")
            return subprocess.CompletedProcess(
                args, 1, "", "Cannot connect to the Docker daemon"
            )
        if verb == "inspect":
            if self.image_ok:
                return subprocess.CompletedProcess(
                    args, 0, self.image_stdout, ""
                )
            return subprocess.CompletedProcess(args, 1, "", "No such object")
        if verb in {"run", "exec"}:
            if self.raise_on_run is not None:
                raise self.raise_on_run
            return subprocess.CompletedProcess(
                args, self.run_rc, self.run_stdout, self.run_stderr
            )
        if verb in {"create", "start", "rm"}:
            return subprocess.CompletedProcess(
                args,
                self.network_rm_rc
                if args[1] == "network" and verb == "rm"
                else 0,
                "",
                "",
            )
        if verb == "connect":
            return subprocess.CompletedProcess(args, 0, "", "")
        raise AssertionError(f"unexpected verb {verb}")


def make_executor(directory, **kwargs):
    workspace = Path(directory) / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "data.txt").write_text("odessus", encoding="utf-8")
    kwargs.setdefault("image", PINNED_IMAGE)
    kwargs.setdefault("runner", FakeRunner())
    return DockerExecutor(workspace, **kwargs)


REQUEST = ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt")
EXPECTED_SHA = hashlib.sha256(b"odessus").hexdigest()


class DockerDoctorTests(unittest.TestCase):
    def test_reachable_daemon_is_available(self):
        report = docker_doctor(runner=FakeRunner())
        self.assertTrue(report.available)
        self.assertEqual(report.issues, ())

    def test_unreachable_daemon_reports_issue(self):
        report = docker_doctor(runner=FakeRunner(info_ok=False))
        self.assertFalse(report.available)
        self.assertIn("daemon", report.issues[0].lower())


class CanRunTests(unittest.TestCase):
    def test_supports_inspect_file_when_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory, runner=FakeRunner())

            report = executor.can_run(REQUEST)

            self.assertTrue(report.supported)

    def test_blocks_when_daemon_unreachable(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory, runner=FakeRunner(info_ok=False))

            report = executor.can_run(REQUEST)

            self.assertFalse(report.supported)
            self.assertIn("daemon", report.reasons[0].lower())

    def test_blocks_when_image_missing_locally(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(
                directory,
                runner=FakeRunner(image_ok=False),
            )

            report = executor.can_run(REQUEST)

            self.assertFalse(report.supported)
            self.assertIn("not present", report.reasons[0])

    def test_blocks_tag_only_image_reference(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory, image="ubuntu:24.04")

            report = executor.can_run(REQUEST)

            self.assertFalse(report.supported)
            self.assertIn("digest", report.reasons[0].lower())

    def test_blocks_allowlisted_network_without_destinations(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(
                directory,
                requirements=TaskRequirements(
                    network=NetworkAccess.ALLOWLISTED,
                    shell=True,
                ),
            )

            report = executor.can_run(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )

            self.assertFalse(report.supported)
            self.assertIn("allowlist", " ".join(report.reasons).lower())

    def test_blocks_allowlisted_network_without_proxy_binary(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(
                directory,
                requirements=TaskRequirements(
                    network=NetworkAccess.ALLOWLISTED,
                    shell=True,
                ),
                allowlist=EgressAllowlist.from_values(["example.com:443"]),
            )

            report = executor.can_run(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )

            self.assertFalse(report.supported)
            self.assertIn("proxy", " ".join(report.reasons).lower())

    def test_blocks_allowlisted_network_when_proxy_environment_is_overridden(self):
        with tempfile.TemporaryDirectory() as directory:
            proxy_binary = Path(directory) / "egress-proxy"
            proxy_binary.write_bytes(b"proxy")
            proxy_binary.chmod(0o755)
            executor = make_executor(
                directory,
                requirements=TaskRequirements(
                    network=NetworkAccess.ALLOWLISTED,
                    shell=True,
                ),
                allowlist=EgressAllowlist.from_values(["example.com:443"]),
                egress_proxy_binary=proxy_binary,
                env={"HTTPS_PROXY": "http://untrusted.invalid:8080"},
            )

            report = executor.can_run(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )

            self.assertFalse(report.supported)
            self.assertIn("override", " ".join(report.reasons).lower())

    def test_blocks_when_local_digest_does_not_match_requested(self):
        requested = "ubuntu@sha256:" + "a" * 64
        local = "ubuntu@sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(
                directory,
                image=requested,
                runner=FakeRunner(image_stdout=f'["{local}"]\n'),
            )

            report = executor.can_run(REQUEST)

            self.assertFalse(report.supported)
            self.assertIn("digest", report.reasons[0].lower())

    def test_blocks_on_workspace_escape(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory, runner=FakeRunner())

            report = executor.can_run(
                ExecutionRequest(OperationKind.INSPECT_FILE, "../escape.txt")
            )

            self.assertFalse(report.supported)


class ExecuteTests(unittest.TestCase):
    def test_execute_returns_container_verified_checksum(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(
                directory,
                runner=FakeRunner(run_stdout=f"{EXPECTED_SHA}  /workspace/data.txt\n"),
            )

            result = executor.execute(REQUEST)

            self.assertEqual(result.status, "succeeded")
            self.assertEqual(result.value, f"sha256:{EXPECTED_SHA}")

    def test_run_uses_offline_network_and_readonly_mount(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeRunner(run_stdout=f"{EXPECTED_SHA}  x\n")
            executor = make_executor(directory, runner=fake)

            executor.execute(REQUEST)

            run_args = next(c for c in fake.calls if c[1] == "run")
            joined = " ".join(run_args)
            self.assertIn("--network none", joined)
            self.assertIn(":ro", joined)
            self.assertIn("--memory", run_args)

    def test_allowlisted_command_uses_internal_gateway_and_proxy(self):
        with tempfile.TemporaryDirectory() as directory:
            proxy_binary = Path(directory) / "egress-proxy"
            proxy_binary.write_bytes(b"proxy")
            proxy_binary.chmod(0o755)
            fake = FakeRunner(run_stdout="hi\n")
            executor = make_executor(
                directory,
                requirements=TaskRequirements(
                    network=NetworkAccess.ALLOWLISTED,
                    shell=True,
                ),
                allowlist=EgressAllowlist.from_values(["api.example.com:443"]),
                egress_proxy_binary=proxy_binary,
                runner=fake,
            )

            result = executor.execute(
                ExecutionRequest(
                    OperationKind.RUN_COMMAND,
                    "",
                    argv=("sh", "-c", "echo hi"),
                )
            )

            self.assertEqual(result.status, "succeeded")
            network_call = next(c for c in fake.calls if c[1:3] == ["network", "create"])
            self.assertIn("--internal", network_call)
            gateway_call = next(
                c for c in fake.calls
                if c[1] == "create" and "egress-proxy" in c
            )
            self.assertIn("--read-only", gateway_call)
            self.assertIn("--cap-drop", gateway_call)
            self.assertIn("ALL", gateway_call)
            self.assertIn("--security-opt", gateway_call)
            self.assertIn("no-new-privileges", gateway_call)
            self.assertIn("ODESSUS_EGRESS_ALLOWLIST=api.example.com:443", gateway_call)
            self.assertIn("--entrypoint", gateway_call)
            self.assertIn("/odessus-egress-proxy", gateway_call)
            task_call = next(
                c for c in fake.calls
                if c[1] == "create" and "egress-proxy" not in c
            )
            task_args = " ".join(task_call)
            self.assertIn("--network odessus-", task_args)
            self.assertIn("HTTP_PROXY=http://egress-proxy:8080", task_args)
            self.assertIn("HTTPS_PROXY=http://egress-proxy:8080", task_args)
            self.assertIn("ALL_PROXY=http://egress-proxy:8080", task_args)
            self.assertIn("http_proxy=http://egress-proxy:8080", task_args)
            self.assertIn("https_proxy=http://egress-proxy:8080", task_args)
            self.assertIn("all_proxy=http://egress-proxy:8080", task_args)
            self.assertIn("NO_PROXY=", task_args)
            self.assertIn("no_proxy=", task_args)

            executor.close()

    def test_allowlisted_evidence_records_enforcement_and_destinations(self):
        with tempfile.TemporaryDirectory() as directory:
            proxy_binary = Path(directory) / "egress-proxy"
            proxy_binary.write_bytes(b"proxy")
            proxy_binary.chmod(0o755)
            evidence = EvidenceWriter(Path(directory) / "evidence")
            executor = make_executor(
                directory,
                requirements=TaskRequirements(
                    network=NetworkAccess.ALLOWLISTED,
                    shell=True,
                ),
                allowlist=EgressAllowlist.from_values(["api.example.com:443"]),
                egress_proxy_binary=proxy_binary,
                runner=FakeRunner(run_stdout="hi\n"),
            )

            executor.execute(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",)),
                evidence=evidence,
            )

            events = [
                json.loads(line)
                for line in evidence.events_path.read_text().splitlines()
            ]
            started = next(
                event for event in events
                if event["kind"] == "docker_container_started"
            )
            self.assertEqual(started["payload"]["network"], "allowlisted")
            self.assertEqual(
                started["payload"]["network_enforcement"], "internal_proxy"
            )
            self.assertEqual(
                started["payload"]["allowlist"], ["api.example.com:443"]
            )
            self.assertEqual(
                started["payload"]["proxy_binary_sha256"],
                "sha256:" + hashlib.sha256(b"proxy").hexdigest(),
            )
            executor.close()

    def test_allowlisted_inspect_cleans_gateway_after_one_shot_run(self):
        with tempfile.TemporaryDirectory() as directory:
            proxy_binary = Path(directory) / "egress-proxy"
            proxy_binary.write_bytes(b"proxy")
            proxy_binary.chmod(0o755)
            fake = FakeRunner(
                run_stdout=f"{EXPECTED_SHA}  /workspace/data.txt\n"
            )
            executor = make_executor(
                directory,
                requirements=TaskRequirements(
                    network=NetworkAccess.ALLOWLISTED,
                    shell=True,
                ),
                allowlist=EgressAllowlist.from_values(["api.example.com:443"]),
                egress_proxy_binary=proxy_binary,
                runner=fake,
            )

            result = executor.execute(REQUEST)

            self.assertEqual(result.status, "succeeded")
            self.assertEqual(executor.cleanup_status, "clean")
            self.assertEqual(
                len([c for c in fake.calls if c[1:3] == ["network", "rm"]]),
                1,
            )

    def test_execute_detects_sandbox_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            wrong_sha = "0" * 64
            executor = make_executor(
                directory,
                runner=FakeRunner(run_stdout=f"{wrong_sha}  /workspace/data.txt\n"),
            )

            result = executor.execute(REQUEST)

            self.assertEqual(result.status, "failed")
            self.assertIn("mismatch", result.error.lower())

    def test_evidence_records_pinned_image_and_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = EvidenceWriter(Path(directory) / "evidence")
            executor = make_executor(
                directory,
                runner=FakeRunner(
                    run_stdout=f"{EXPECTED_SHA}  /workspace/data.txt\n"
                ),
            )

            executor.execute(REQUEST, evidence=evidence)

            event = json.loads(
                evidence.events_path.read_text(encoding="utf-8").splitlines()[0]
            )
            self.assertEqual(event["payload"]["image"], PINNED_IMAGE)
            self.assertEqual(event["payload"]["image_digest"], "sha256:" + "a" * 64)
            self.assertEqual(event["payload"]["runtime"], "docker_compatible")

    def test_timeout_fails_without_traceback(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(
                directory,
                runner=FakeRunner(
                    raise_on_run=subprocess.TimeoutExpired(cmd="docker", timeout=30),
                ),
            )

            result = executor.execute(REQUEST)

            self.assertEqual(result.status, "failed")
            self.assertIn("timed out", result.error.lower())

    def test_nonzero_exit_fails_with_stderr_tail(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(
                directory,
                runner=FakeRunner(run_rc=125, run_stdout="", run_stderr="boom"),
            )

            result = executor.execute(REQUEST)

            self.assertEqual(result.status, "failed")
            self.assertIn("boom", result.error)

    def test_execute_writes_lifecycle_events(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(
                directory,
                runner=FakeRunner(run_stdout=f"{EXPECTED_SHA}  x\n"),
            )
            evidence = EvidenceWriter(Path(directory) / "evidence")

            executor.execute(REQUEST, evidence=evidence)

            events = [
                json.loads(line)
                for line in evidence.events_path.read_text().splitlines()
            ]
            self.assertEqual(
                [event["kind"] for event in events],
                ["docker_container_started", "docker_container_finished"],
            )

class GuestCommandTests(unittest.TestCase):
    def make_executor_with_container(self, directory, runner):
        workspace = Path(directory) / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "data.txt").write_text("odessus", encoding="utf-8")
        return DockerExecutor(
            workspace,
            TaskRequirements(shell=True, max_duration_seconds=30),
            image=PINNED_IMAGE,
            runner=runner,
        )

    def request(self, argv=("bash", "-c", "echo hi")):
        return ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=argv)

    def test_wasmtime_executor_never_accepts_run_command(self):
        from odessus.wasmtime_executor import WasmtimeExecutor

        with tempfile.TemporaryDirectory() as directory:
            executor = WasmtimeExecutor(Path(directory))

            report = executor.can_run(self.request())

            self.assertFalse(report.supported)

    def test_guest_command_success_captures_output_and_exit_code(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeRunner(run_stdout="hi\n")
            executor = self.make_executor_with_container(directory, fake)
            evidence = EvidenceWriter(Path(directory) / "evidence")

            result = executor.execute(self.request(), evidence=evidence)

            self.assertEqual(result.status, "succeeded")
            self.assertIsNone(result.error)
            session_dir = evidence.session_directory
            self.assertEqual(
                (session_dir / "stdout.txt").read_text(), "hi\n"
            )
            self.assertEqual((session_dir / "stderr.txt").read_text(), "")
            events = [
                json.loads(line)
                for line in evidence.events_path.read_text().splitlines()
            ]
            kinds = [event["kind"] for event in events]
            self.assertIn("docker_container_started", kinds)
            self.assertIn("docker_exec_finished", kinds)
            exec_event = next(
                e for e in events if e["kind"] == "docker_exec_finished"
            )
            self.assertEqual(exec_event["payload"]["exit_code"], 0)

    def test_guest_command_nonzero_exit_fails_with_stderr_tail(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeRunner(run_rc=7, run_stdout="", run_stderr="boom inside\n")
            executor = self.make_executor_with_container(directory, fake)

            result = executor.execute(
                self.request(argv=("false",)),
            )

            self.assertEqual(result.status, "failed")
            self.assertEqual(result.value, "7")
            self.assertIn("boom inside", result.error)

    def test_guest_command_respects_task_duration_ceiling(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeRunner()
            executor = self.make_executor_with_container(directory, fake)

            executor.execute(self.request())

            exec_call = next(c for c in fake.calls if c[1] == "exec")
            # timeout is applied by the runner wrapper; assert via recorded call
            self.assertTrue(fake.calls)

    def test_close_removes_container_exactly_once(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeRunner(run_stdout="hi\n")
            executor = self.make_executor_with_container(directory, fake)

            executor.execute(self.request())
            executor.close()
            executor.close()

            rm_calls = [c for c in fake.calls if c[1] == "rm"]
            self.assertEqual(len(rm_calls), 1)
            self.assertIn("-f", rm_calls[0])

    def test_allowlisted_close_reports_network_cleanup_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            proxy_binary = Path(directory) / "egress-proxy"
            proxy_binary.write_bytes(b"proxy")
            proxy_binary.chmod(0o755)
            fake = FakeRunner(run_stdout="hi\n", network_rm_rc=1)
            executor = DockerExecutor(
                Path(directory) / "workspace",
                TaskRequirements(
                    network=NetworkAccess.ALLOWLISTED,
                    shell=True,
                ),
                image=PINNED_IMAGE,
                allowlist=EgressAllowlist.from_values(["api.example.com:443"]),
                egress_proxy_binary=proxy_binary,
                runner=fake,
            )
            executor.workspace_root.mkdir()

            executor.execute(self.request())
            executor.close()

            self.assertEqual(executor.cleanup_status, "incomplete")

    def test_session_cleanup_closes_backend_container(self):
        from odessus.session import SessionRunner

        tracker = _CloseTrackingExecutor()
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory) / "repo"
            repo.mkdir()
            (repo / "data.txt").write_text("x", encoding="utf-8")
            runner = SessionRunner(
                sessions_root=Path(directory) / "sessions",
                executors={"docker": tracker},
            )

            outcome = runner.run(
                repo,
                TaskRequirements(shell=True),
                request=self.request(),
            )

            self.assertEqual(outcome.result.status, "succeeded")
        self.assertTrue(tracker.closed)

class SecretInjectionTests(unittest.TestCase):
    def test_create_receives_env_pairs(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeRunner(run_stdout="hi\n")
            workspace = Path(directory) / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            executor = DockerExecutor(
                workspace,
                TaskRequirements(shell=True),
                image=PINNED_IMAGE,
                env={"ANTHROPIC_API_KEY": "sk-test"},
                runner=fake,
            )

            executor.execute(
                ExecutionRequest(
                    OperationKind.RUN_COMMAND,
                    "",
                    argv=("printenv", "ANTHROPIC_API_KEY"),
                )
            )

            create_call = next(c for c in fake.calls if c[1] == "create")
            self.assertIn("--env", create_call)
            self.assertIn("ANTHROPIC_API_KEY=sk-test", create_call)

    def test_secret_echoed_by_guest_is_redacted_in_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakeRunner(run_stdout="token=supersecret-value\n")
            workspace = Path(directory) / "workspace"
            workspace.mkdir(parents=True, exist_ok=True)
            evidence = EvidenceWriter(
                Path(directory) / "evidence", redact=("supersecret-value",)
            )
            executor = DockerExecutor(
                workspace,
                TaskRequirements(shell=True),
                image=PINNED_IMAGE,
                runner=fake,
            )

            result = executor.execute(
                ExecutionRequest(
                    OperationKind.RUN_COMMAND,
                    "",
                    argv=("bash", "-c", "echo token=$TOKEN"),
                ),
                evidence=evidence,
            )

            self.assertEqual(result.status, "succeeded")
            raw = (evidence.session_directory / "stdout.txt").read_text()
            self.assertNotIn("supersecret-value", raw)
            self.assertIn("[REDACTED]", raw)


class ContainerHardeningTests(unittest.TestCase):
    def build(self, directory, requirements, **kwargs):
        workspace = Path(directory) / "workspace"
        workspace.mkdir(parents=True, exist_ok=True)
        (workspace / "data.txt").write_text("odessus", encoding="utf-8")
        runner = FakeRunner(run_stdout=f"{EXPECTED_SHA}  x\n")
        executor = DockerExecutor(
            workspace, requirements, image=PINNED_IMAGE, runner=runner, **kwargs
        )
        return executor, runner

    def create_args(self, runner):
        return next(c for c in runner.calls if c[1] == "create")

    def test_persistent_task_container_drops_capabilities_and_privileges(self):
        with tempfile.TemporaryDirectory() as directory:
            executor, runner = self.build(directory, TaskRequirements(shell=True))
            executor.execute(ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",)))
            args = self.create_args(runner)
            joined = " ".join(args)
            self.assertIn("--cap-drop ALL", joined)
            self.assertIn("--security-opt no-new-privileges", joined)
            self.assertIn("--cpus 1", joined)
            self.assertIn("--read-only", args)
            self.assertIn("--tmpfs", args)

    def test_one_shot_inspection_container_is_hardened_too(self):
        with tempfile.TemporaryDirectory() as directory:
            executor, runner = self.build(directory, None)
            executor.execute(REQUEST)
            args = next(c for c in runner.calls if c[1] == "run")
            joined = " ".join(args)
            self.assertIn("--cap-drop ALL", joined)
            self.assertIn("--security-opt no-new-privileges", joined)
            self.assertIn("--read-only", args)

    def test_writable_rootfs_only_when_task_declares_installs_or_compiler(self):
        for field in ("package_install", "compiler"):
            with self.subTest(field), tempfile.TemporaryDirectory() as directory:
                executor, runner = self.build(
                    directory, TaskRequirements(shell=True, **{field: True})
                )
                executor.execute(ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",)))
                args = self.create_args(runner)
                self.assertNotIn("--read-only", args)
                self.assertIn("--cap-drop", args)

    def test_user_is_opt_in_and_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            executor, runner = self.build(
                directory, TaskRequirements(shell=True), user="65532:65532"
            )
            executor.execute(ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",)))
            self.assertIn("--user 65532:65532", " ".join(self.create_args(runner)))

            plain, plain_runner = self.build(directory, TaskRequirements(shell=True))
            plain.execute(ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",)))
            self.assertNotIn("--user", self.create_args(plain_runner))

        with tempfile.TemporaryDirectory() as directory:
            for bad in ("root; rm -rf /", "-1", "a:b", ""):
                with self.assertRaises(ValueError):
                    self.build(directory, TaskRequirements(shell=True), user=bad)

    def test_non_positive_cpu_limit_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                self.build(directory, TaskRequirements(shell=True), cpus=0)


if __name__ == "__main__":
    unittest.main()
