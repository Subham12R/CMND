import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from odessus.docker_executor import DockerExecutor, docker_doctor
from odessus.evidence import EvidenceWriter
from odessus.microvm import MicrovmDoctorReport
from odessus.models import ExecutionRequest, OperationKind


class FakeRunner:
    """Canned `docker` CLI: maps the verb (args[1]) to an outcome."""

    def __init__(self, *, info_ok=True, image_ok=True, run_stdout="", run_rc=0,
                 run_stderr="", raise_on_run=None):
        self.info_ok = info_ok
        self.image_ok = image_ok
        self.run_stdout = run_stdout
        self.run_rc = run_rc
        self.run_stderr = run_stderr
        self.raise_on_run = raise_on_run
        self.calls: list[list[str]] = []

    def __call__(self, args, timeout):
        self.calls.append(list(args))
        verb = "inspect" if args[1] == "image" else args[1]
        if verb == "info":
            if self.info_ok:
                return subprocess.CompletedProcess(args, 0, "27.0.0\n", "")
            return subprocess.CompletedProcess(
                args, 1, "", "Cannot connect to the Docker daemon"
            )
        if verb == "inspect":
            if self.image_ok:
                return subprocess.CompletedProcess(args, 0, "{}\n", "")
            return subprocess.CompletedProcess(args, 1, "", "No such object")
        if verb == "run":
            if self.raise_on_run is not None:
                raise self.raise_on_run
            return subprocess.CompletedProcess(
                args, self.run_rc, self.run_stdout, self.run_stderr
            )
        raise AssertionError(f"unexpected verb {verb}")


def make_executor(directory, **kwargs):
    workspace = Path(directory) / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "data.txt").write_text("odessus", encoding="utf-8")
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


if __name__ == "__main__":
    unittest.main()
