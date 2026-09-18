from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from odessus.docker_executor import DockerExecutor, docker_doctor
from odessus.egress_policy import EgressAllowlist
from odessus.models import (
    ExecutionRequest,
    FileSystemAccess,
    NetworkAccess,
    OperationKind,
    TaskRequirements,
)
from odessus.session import SessionRunner
from odessus.workspace import hash_tree


REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_REPO = REPO_ROOT / "tests" / "fixtures" / "demo_repo"


@unittest.skipUnless(
    os.environ.get("ODESSUS_DOCKER_INTEGRATION") == "1",
    "set ODESSUS_DOCKER_INTEGRATION=1 for the opt-in OrbStack proof",
)
class DockerIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.image = os.environ.get("ODESSUS_DOCKER_IMAGE")
        self.proxy_binary = os.environ.get("ODESSUS_DOCKER_EGRESS_PROXY_BINARY")
        hosts = os.environ.get("ODESSUS_DOCKER_ALLOW_HOSTS")
        if not self.image:
            self.skipTest("ODESSUS_DOCKER_IMAGE is not configured")
        if not self.proxy_binary:
            self.skipTest("ODESSUS_DOCKER_EGRESS_PROXY_BINARY is not configured")
        if not Path(self.proxy_binary).is_absolute() or not Path(self.proxy_binary).is_file():
            self.skipTest("configured egress proxy binary is missing")
        try:
            self.allowlist = EgressAllowlist.from_csv(hosts)
        except ValueError as error:
            self.skipTest(f"invalid integration allowlist: {error}")
        if "example.com:443" not in self.allowlist.values:
            self.skipTest("integration allowlist must include example.com:443")
        report = docker_doctor()
        if not report.available:
            self.skipTest("OrbStack/Docker is unavailable: " + "; ".join(report.issues))

    def _runner(self, sessions_root: Path) -> SessionRunner:
        return SessionRunner(
            sessions_root=sessions_root,
            executors={
                "docker": lambda workspace, requirements: DockerExecutor(
                    workspace,
                    requirements,
                    image=self.image,
                    allowlist=self.allowlist,
                    egress_proxy_binary=Path(self.proxy_binary),
                )
            },
        )

    def _requirements(self) -> TaskRequirements:
        return TaskRequirements(
            filesystem=FileSystemAccess.SCOPED_WRITE,
            network=NetworkAccess.ALLOWLISTED,
            shell=True,
        )

    def test_allowed_https_request_uses_internal_proxy_and_cleans_up(self):
        source_hash = hash_tree(DEMO_REPO)
        with tempfile.TemporaryDirectory() as directory:
            outcome = self._runner(Path(directory) / "sessions").run(
                DEMO_REPO,
                self._requirements(),
                request=ExecutionRequest(
                    OperationKind.RUN_COMMAND,
                    "",
                    argv=("sh", "-c", "curl --fail --silent https://example.com/"),
                ),
            )
            evidence_text = (outcome.session_directory / "events.jsonl").read_text(
                encoding="utf-8"
            )

        self.assertEqual(outcome.result.status, "succeeded")
        self.assertEqual(outcome.cleanup_status, "clean")
        self.assertTrue(outcome.original_unchanged)
        self.assertEqual(hash_tree(DEMO_REPO), source_hash)
        self.assertIn('"network_enforcement": "internal_proxy"', evidence_text)
        self.assertIn('"runtime": "orbstack"', evidence_text)

    def test_unlisted_https_request_is_denied_by_gateway(self):
        with tempfile.TemporaryDirectory() as directory:
            outcome = self._runner(Path(directory) / "sessions").run(
                DEMO_REPO,
                self._requirements(),
                request=ExecutionRequest(
                    OperationKind.RUN_COMMAND,
                    "",
                    argv=("sh", "-c", "curl --fail --silent https://example.org/"),
                ),
            )

        self.assertEqual(outcome.result.status, "failed")
        self.assertEqual(outcome.cleanup_status, "clean")
        self.assertTrue(outcome.original_unchanged)


if __name__ == "__main__":
    unittest.main()
