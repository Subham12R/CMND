import json
import os
import platform
import tempfile
import unittest
from pathlib import Path

from odessus.apple_virtualization import (
    apple_virtualization_doctor,
    load_apple_virtualization_config,
)
from odessus.apple_virtualization_executor import AppleVirtualizationExecutor
from odessus.models import (
    ExecutionRequest,
    NetworkAccess,
    OperationKind,
    Sensitivity,
    TaskRequirements,
)
from odessus.session import SessionRunner
from odessus.workspace import hash_tree


class AppleVirtualizationIntegrationTests(unittest.TestCase):
    def setUp(self):
        if os.environ.get("ODESSUS_APPLE_VIRTUALIZATION_INTEGRATION") != "1":
            self.skipTest("Apple Virtualization integration is disabled")
        if platform.system() != "Darwin":
            self.skipTest("Apple Virtualization integration requires macOS")
        if platform.machine() != "arm64":
            self.skipTest("Apple Virtualization integration requires macOS arm64")

        config, issues = load_apple_virtualization_config(os.environ)
        if issues:
            self.skipTest("Apple Virtualization configuration: " + "; ".join(issues))
        assert config is not None
        report = apple_virtualization_doctor(config=config)
        if not report.executor_available:
            self.skipTest("Apple Virtualization prerequisites: " + "; ".join(report.issues))
        self.config = config

    def test_real_vm_runs_harmless_argv_and_cleans_up(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repository = root / "repository"
            repository.mkdir()
            (repository / "data.txt").write_text("fixture\n", encoding="utf-8")
            sessions = root / "sessions"
            source_hash = hash_tree(repository)
            created_executors = []

            def factory(workspace, requirements):
                executor = AppleVirtualizationExecutor(
                    workspace,
                    requirements,
                    self.config,
                )
                created_executors.append(executor)
                return executor

            runner = SessionRunner(
                sessions_root=sessions,
                executors={"apple_virtualization": factory},
                approval_granted=True,
            )
            outcome = runner.run(
                repository,
                TaskRequirements(
                    network=NetworkAccess.NONE,
                    native_processes=True,
                    sensitivity=Sensitivity.HIGH,
                ),
                request=ExecutionRequest(
                    OperationKind.RUN_COMMAND,
                    "",
                    argv=("/bin/true",),
                ),
            )

            self.assertEqual(outcome.result.status, "succeeded")
            self.assertEqual(outcome.decision.isolation_mode.value, "apple_virtualization")
            self.assertTrue(outcome.original_unchanged)
            self.assertEqual(outcome.cleanup_status, "clean")
            self.assertEqual(hash_tree(repository), source_hash)
            self.assertFalse(
                (outcome.session_directory / "apple-vm-rootfs.ext4").exists()
            )
            self.assertTrue(created_executors)
            self.assertIsNone(created_executors[0]._process)

            events = [
                json.loads(line)
                for line in (outcome.session_directory / "events.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            ready = next(event for event in events if event["kind"] == "apple_vm_ready")
            self.assertEqual(ready["payload"]["isolation_mode"], "apple_virtualization")
            self.assertEqual(ready["payload"]["network_devices"], [])


if __name__ == "__main__":
    unittest.main()
