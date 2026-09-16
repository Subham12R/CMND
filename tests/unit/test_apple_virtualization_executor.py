import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from odessus.apple_virtualization import (
    AppleVirtualizationConfig,
    AppleVirtualizationReport,
)
from odessus.evidence import EvidenceWriter
from odessus.models import (
    ExecutionRequest,
    FileSystemAccess,
    NetworkAccess,
    OperationKind,
    TaskRequirements,
)
from odessus.apple_virtualization_executor import AppleVirtualizationExecutor


class FakeStream:
    def __init__(self):
        self.lines = []
        self.closed = False
        self.raise_timeout = False

    def append(self, value):
        self.lines.append(value)

    def readline(self, size=-1):
        if not self.lines:
            if self.raise_timeout:
                raise TimeoutError("fake helper response timeout")
            return ""
        value = self.lines.pop(0)
        return value if size < 0 else value[:size]

    def read(self, size=-1):
        return ""

    def close(self):
        self.closed = True


class FakeStdin:
    def __init__(self, process):
        self.process = process
        self.closed = False

    def write(self, value):
        self.process.writes.append(value)
        request = json.loads(value)
        self.process.requests.append(request)
        if request["op"] == "ready":
            self.process.stdout.append(
                json.dumps(
                    {
                        "version": 1,
                        "id": request["id"],
                        "status": "ready",
                        "isolation_mode": "apple_virtualization",
                    }
                )
                + "\n"
            )
            if self.process.timeout_after_ready:
                self.process.stdout.raise_timeout = True
        elif request["op"] == "shutdown" and self.process.shutdown_ack:
            self.process.stdout.append(
                json.dumps(
                    {
                        "version": 1,
                        "id": request["id"],
                        "status": "shutdown",
                    }
                )
                + "\n"
            )
        elif self.process.responses:
            response = json.loads(self.process.responses.pop(0))
            if self.process.rewrite_response_id:
                response["id"] = request["id"]
            self.process.stdout.append(json.dumps(response) + "\n")
        return len(value)

    def flush(self):
        return None

    def close(self):
        self.closed = True


class FakeProcess:
    def __init__(self, responses=(), *, timeout_after_ready=False, shutdown_ack=True):
        self.stdout = FakeStream()
        self.stderr = FakeStream()
        self.timeout_after_ready = timeout_after_ready
        self.shutdown_ack = shutdown_ack
        self.writes = []
        self.requests = []
        self.responses = list(responses)
        self.rewrite_response_id = True
        self.stdin = FakeStdin(self)
        self.terminated = False
        self.killed = False
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        self.returncode = self.returncode if self.returncode is not None else 0
        return self.returncode


class AppleVirtualizationExecutorTests(unittest.TestCase):
    def make_fixture(self, responses=(), *, requirements=None, report=None, process=None):
        directory = tempfile.TemporaryDirectory()
        root = Path(directory.name)
        workspace = root / "workspace"
        workspace.mkdir()
        (workspace / "data.txt").write_text("odessus", encoding="utf-8")
        helper = root / "helper"
        helper.write_text("helper", encoding="utf-8")
        helper.chmod(0o755)
        kernel = root / "Image"
        kernel.write_text("kernel", encoding="utf-8")
        rootfs = root / "rootfs.ext4"
        rootfs.write_text("rootfs", encoding="utf-8")
        process = process or FakeProcess(responses)
        calls = []

        def factory(argv, **kwargs):
            calls.append((argv, kwargs))
            return process

        report = report or AppleVirtualizationReport(
            host_capable=True,
            executor_available=True,
            architecture="arm64",
        )
        config = AppleVirtualizationConfig(helper, kernel, rootfs)
        executor = AppleVirtualizationExecutor(
            workspace,
            requirements or TaskRequirements(native_processes=True),
            config,
            doctor_fn=lambda config: report,
            process_factory=factory,
        )
        return directory, root, executor, process, calls

    @staticmethod
    def response(request_id, *, status="succeeded", stdout="", stderr="", exit_code=0, output_truncated=False):
        return json.dumps(
            {
                "version": 1,
                "id": request_id,
                "status": status,
                "exit_code": exit_code,
                "stdout": stdout,
                "stderr": stderr,
                "output_truncated": output_truncated,
            }
        ) + "\n"

    def test_can_run_never_starts_helper(self):
        directory, root, executor, process, calls = self.make_fixture()
        try:
            report = executor.can_run(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )
        finally:
            directory.cleanup()

        self.assertTrue(report.supported)
        self.assertEqual(calls, [])

    def test_can_run_refuses_missing_asset_without_starting_helper(self):
        directory, root, executor, process, calls = self.make_fixture(
            report=AppleVirtualizationReport(
                host_capable=True,
                executor_available=False,
                architecture="arm64",
                issues=("Apple Virtualization rootfs is missing",),
            )
        )
        try:
            report = executor.can_run(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )
        finally:
            directory.cleanup()

        self.assertFalse(report.supported)
        self.assertIn("rootfs", report.reasons[0])
        self.assertEqual(calls, [])

    def test_can_run_rejects_network_access(self):
        directory, root, executor, process, calls = self.make_fixture(
            requirements=TaskRequirements(
                native_processes=True,
                network=NetworkAccess.ALLOWLISTED,
            )
        )
        try:
            report = executor.can_run(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )
        finally:
            directory.cleanup()

        self.assertFalse(report.supported)
        self.assertIn("no network", report.reasons[0])
        self.assertEqual(calls, [])

    def test_execute_sends_argv_and_records_apple_isolation(self):
        directory, root, executor, process, calls = self.make_fixture()
        evidence = EvidenceWriter(root / "evidence")
        process.responses = [self.response("ignored", stdout="hello")]
        try:
            result = executor.execute(
                ExecutionRequest(
                    OperationKind.RUN_COMMAND,
                    "",
                    argv=("/bin/echo", "hello"),
                ),
                evidence=evidence,
            )
            self.assertEqual(result.status, "succeeded")
            self.assertEqual(len(calls), 1)
            argv = calls[0][0]
            self.assertIn("--kernel", argv)
            self.assertIn("--rootfs-copy", argv)
            self.assertIn("--workspace", argv)
            self.assertIn("--workspace-mode", argv)
            self.assertNotIn("--network", argv)
            self.assertEqual(process.requests[-1]["argv"], ["/bin/echo", "hello"])
            events = [
                json.loads(line)
                for line in evidence.events_path.read_text().splitlines()
            ]
            ready = next(event for event in events if event["kind"] == "apple_vm_ready")
            self.assertEqual(ready["payload"]["isolation_mode"], "apple_virtualization")
            self.assertEqual(ready["payload"]["network_devices"], [])
        finally:
            executor.close()
            directory.cleanup()

    def test_rootfs_template_is_copied_per_session(self):
        directory, root, executor, process, calls = self.make_fixture()
        process.responses = [self.response("ignored")]
        copy_path = root / "apple-vm-rootfs.ext4"
        try:
            result = executor.execute(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )
            self.assertEqual(result.status, "succeeded")
            self.assertTrue(copy_path.exists())
            self.assertEqual(copy_path.read_text(encoding="utf-8"), "rootfs")
            self.assertEqual(
                hashlib.sha256(copy_path.read_bytes()).hexdigest(),
                hashlib.sha256((root / "rootfs.ext4").read_bytes()).hexdigest(),
            )
        finally:
            executor.close()
            self.assertFalse(copy_path.exists())
            directory.cleanup()

    def test_inspect_file_cross_checks_guest_checksum_with_host_checksum(self):
        directory, root, executor, process, calls = self.make_fixture()
        digest = hashlib.sha256(b"odessus").hexdigest()
        process.responses = [
            self.response("ignored", stdout=f"{digest}  /workspace/data.txt\n")
        ]
        try:
            result = executor.execute(
                ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt")
            )
        finally:
            executor.close()
            directory.cleanup()

        self.assertEqual(result.status, "succeeded")
        self.assertEqual(result.value, f"sha256:{digest}")
        exec_request = next(
            request for request in process.requests if request["op"] == "exec"
        )
        self.assertEqual(exec_request["argv"], ["sha256sum", "/workspace/data.txt"])

    def test_guest_checksum_mismatch_fails(self):
        directory, root, executor, process, calls = self.make_fixture()
        process.responses = [self.response("ignored", stdout="0" * 64 + "  x\n")]
        try:
            result = executor.execute(
                ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt")
            )
        finally:
            executor.close()
            directory.cleanup()

        self.assertEqual(result.status, "failed")
        self.assertIn("sandbox mismatch", result.error)

    def test_output_is_bounded_and_written_to_evidence(self):
        directory, root, executor, process, calls = self.make_fixture()
        evidence = EvidenceWriter(root / "evidence")
        process.responses = [
            self.response("ignored", stdout="x" * 60_000, output_truncated=True)
        ]
        try:
            result = executor.execute(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",)),
                evidence=evidence,
            )
            self.assertEqual(result.status, "succeeded")
            self.assertLessEqual((root / "evidence" / "stdout.txt").stat().st_size, 100_000)
        finally:
            executor.close()
            directory.cleanup()

    def test_mismatched_helper_response_fails_without_fallback(self):
        directory, root, executor, process, calls = self.make_fixture()
        process.responses = [self.response("other")]
        process.rewrite_response_id = False
        try:
            result = executor.execute(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )
        finally:
            executor.close()
            directory.cleanup()

        self.assertEqual(result.status, "failed")
        self.assertIn("protocol", result.error.lower())
        self.assertEqual(len(calls), 1)

    def test_malformed_helper_response_fails_without_fallback(self):
        directory, root, executor, process, calls = self.make_fixture()
        process.responses = ["not-json\n"]
        try:
            result = executor.execute(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )
        finally:
            executor.close()
            directory.cleanup()

        self.assertEqual(result.status, "failed")
        self.assertIn("protocol", result.error.lower())
        self.assertEqual(len(calls), 1)

    def test_close_is_idempotent_and_records_clean_shutdown(self):
        directory, root, executor, process, calls = self.make_fixture()
        process.responses = [self.response("ignored")]
        try:
            executor.execute(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )
            executor.close()
            executor.close()
        finally:
            directory.cleanup()

        shutdowns = [request for request in process.requests if request["op"] == "shutdown"]
        self.assertEqual(len(shutdowns), 1)
        self.assertEqual(executor.cleanup_status, "clean")

    def test_command_timeout_stops_helper_and_returns_failed(self):
        process = FakeProcess(timeout_after_ready=True)
        directory, root, executor, process, calls = self.make_fixture(process=process)
        try:
            result = executor.execute(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )
        finally:
            executor.close()
            directory.cleanup()

        self.assertEqual(result.status, "failed")
        self.assertTrue(process.terminated or process.killed)

    def test_shutdown_failure_is_incomplete(self):
        process = FakeProcess(shutdown_ack=False)
        directory, root, executor, process, calls = self.make_fixture(process=process)
        process.responses = [self.response("ignored")]
        try:
            result = executor.execute(
                ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",))
            )
            executor.close()
            self.assertEqual(result.status, "succeeded")
            self.assertEqual(executor.cleanup_status, "incomplete")
        finally:
            directory.cleanup()


if __name__ == "__main__":
    unittest.main()
