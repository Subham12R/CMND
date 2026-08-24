import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from odessus.evidence import EvidenceWriter
from odessus.models import (
    ExecutionRequest,
    OperationKind,
)
from odessus.wasmtime_executor import WasmtimeExecutor


def make_executor(directory, **kwargs):
    workspace = Path(directory) / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "data.txt").write_text("odessus", encoding="utf-8")
    return WasmtimeExecutor(workspace, **kwargs)


class CanRunTests(unittest.TestCase):
    def test_supports_inspect_file_within_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory)

            report = executor.can_run(
                ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt")
            )

            self.assertTrue(report.supported)
            self.assertEqual(report.reasons, ())

    def test_rejects_workspace_escape_advisively(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory)

            report = executor.can_run(
                ExecutionRequest(OperationKind.INSPECT_FILE, "../escape.txt")
            )

            self.assertFalse(report.supported)
            self.assertIn("escapes", report.reasons[0])

    def test_rejects_file_beyond_input_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory, max_file_bytes=3)

            report = executor.can_run(
                ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt")
            )

            self.assertFalse(report.supported)
            self.assertIn("input limit", report.reasons[0])

    def test_rejects_missing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory)

            report = executor.can_run(
                ExecutionRequest(OperationKind.INSPECT_FILE, "nope.txt")
            )

            self.assertFalse(report.supported)
            self.assertIn("not found", report.reasons[0])


class ExecuteTests(unittest.TestCase):
    def test_execute_returns_sandbox_verified_checksum(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory)

            result = executor.execute(
                ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt")
            )

            digest = hashlib.sha256(b"odessus").hexdigest()
            self.assertEqual(result.status, "succeeded")
            self.assertEqual(result.value, f"sha256:{digest}")
            self.assertIsNone(result.error)

    def test_execute_blocks_when_capability_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory)

            result = executor.execute(
                ExecutionRequest(OperationKind.INSPECT_FILE, "missing.txt")
            )

            self.assertEqual(result.status, "blocked")
            self.assertIn("not found", result.error)

    def test_execute_blocks_on_workspace_escape(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory)

            result = executor.execute(
                ExecutionRequest(OperationKind.INSPECT_FILE, "../outside.txt")
            )

            self.assertEqual(result.status, "blocked")

    def test_fuel_exhaustion_fails_without_traceback(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory, fuel=1)

            result = executor.execute(
                ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt")
            )

            self.assertEqual(result.status, "failed")
            self.assertIn("fuel", result.error.lower())

    def test_execute_writes_started_and_finished_events(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = make_executor(directory)
            evidence = EvidenceWriter(Path(directory) / "evidence")

            executor.execute(
                ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt"),
                evidence=evidence,
            )

            events = [
                json.loads(line)
                for line in evidence.events_path.read_text().splitlines()
            ]
            self.assertEqual(
                [event["kind"] for event in events],
                ["wasmtime_started", "wasmtime_finished"],
            )
            self.assertEqual(
                events[-1]["payload"]["operation"],
                "inspect_file",
            )


if __name__ == "__main__":
    unittest.main()
