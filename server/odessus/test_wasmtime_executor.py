
import tempfile
import unittest
from pathlib import Path
import json

from odessus.evidence import EvidenceWriter

from odessus.wasmtime_executor import WasmtimeExecutor
from odessus.workspace import WorkspacePathError


class WasmtimeExecutorTests(unittest.TestCase):

    def test_success_writes_start_and_finish_events(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace"
            workspace.mkdir()
            (workspace / "input.txt").write_text("hello")

            evidence = EvidenceWriter(
                Path(directory) / "evidence"
            )
            executor = WasmtimeExecutor(workspace)

            result = executor.read_file_size(
                "input.txt",
                evidence=evidence,
            )

            self.assertEqual(result, 5)

            events = [
                json.loads(line)
                for line in evidence.events_path.read_text().splitlines()
            ]

            self.assertEqual(
                [event["kind"] for event in events],
                [
                    "wasmtime_started",
                    "wasmtime_finished",
                ],
            )

    def test_failure_writes_failure_event(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace"
            workspace.mkdir()

            evidence = EvidenceWriter(
                Path(directory) / "evidence"
            )
            executor = WasmtimeExecutor(workspace)

            with self.assertRaises(WorkspacePathError):
                executor.read_file_size(
                    "../outside.txt",
                    evidence=evidence,
                )

            events = [
                json.loads(line)
                for line in evidence.events_path.read_text().splitlines()
            ]

            self.assertEqual(
                events[-1]["kind"],
                "wasmtime_failed",
            )


    def test_reads_file_size_through_wasmtime(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "input.txt").write_text("hello")

            executor = WasmtimeExecutor(workspace)

            self.assertEqual(
                executor.read_file_size("input.txt"),
                5,
            )

    def test_workspace_escape_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            executor = WasmtimeExecutor(workspace)

            with self.assertRaises(WorkspacePathError):
                executor.read_file_size("../outside.txt")

    def test_file_limit_is_enforced_before_wasmtime(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "large.txt").write_text("12345")

            executor = WasmtimeExecutor(
                workspace,
                max_file_bytes=3,
            )

            with self.assertRaises(ValueError):
                executor.read_file_size("large.txt")


if __name__ == "__main__":
    unittest.main()
