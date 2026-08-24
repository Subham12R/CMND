import json
import os
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from odessus.cli import main


REQUIRED_ENV = (
    "ODESSUS_FIRECRACKER_BIN",
    "ODESSUS_FIRECRACKER_KERNEL",
    "ODESSUS_FIRECRACKER_ROOTFS",
)


def run_cli(args):
    output = StringIO()
    with redirect_stdout(output):
        code = main(args)
    return code, output.getvalue()


class MicrovmBootCliTests(unittest.TestCase):
    def test_boot_without_assets_is_blocked_exit_two(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            code, out = run_cli(["microvm", "boot", "--json"])

        self.assertEqual(code, 2)
        doc = json.loads(out)
        self.assertEqual(doc["isolation_mode"], "unavailable")
        self.assertTrue(any("ODESSUS_FIRECRACKER" in issue for issue in doc["issues"]))

    def test_boot_blocked_when_doctor_reports_issues(self):
        env = {name: "/nonexistent/" + name for name in REQUIRED_ENV}
        with mock.patch.dict(os.environ, env, clear=True):
            code, out = run_cli(["microvm", "boot", "--json"])

        self.assertEqual(code, 2)
        doc = json.loads(out)
        self.assertEqual(doc["isolation_mode"], "unavailable")
        self.assertTrue(doc["issues"])

    def test_boot_human_output_lists_issues(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            code, out = run_cli(["microvm", "boot"])

        self.assertEqual(code, 2)
        self.assertIn("unavailable", out)


@unittest.skipUnless(
    all(os.environ.get(name) for name in REQUIRED_ENV),
    "opt-in: point ODESSUS_FIRECRACKER_BIN/_KERNEL/_ROOTFS at valid assets "
    "(requires Linux with /dev/kvm for an actual boot)",
)
class FirecrackerIntegrationTests(unittest.TestCase):
    """Runs only when environment-owned VM assets are configured.

    On a host where Firecracker genuinely cannot run (macOS, no /dev/kvm),
    the lifecycle proof is skipped WITH that explanation, and the doctor
    truthfulness test still executes — per spec, nothing may fake-pass.
    """

    def _config(self):
        from odessus.microvm import FirecrackerConfig

        return FirecrackerConfig(
            binary=Path(os.environ["ODESSUS_FIRECRACKER_BIN"]),
            kernel=Path(os.environ["ODESSUS_FIRECRACKER_KERNEL"]),
            rootfs=Path(os.environ["ODESSUS_FIRECRACKER_ROOTFS"]),
        )

    def test_doctor_reports_host_truthfully(self):
        from odessus.microvm import doctor

        report = doctor(self._config())
        if report.available:
            self.assertEqual(report.issues, ())
        else:
            # Unavailability must always come with named reasons.
            self.assertTrue(report.issues)

    def test_boot_and_shutdown_lifecycle(self):
        import tempfile
        import time

        from odessus.evidence import EvidenceWriter
        from odessus.firecracker_executor import FirecrackerExecutor
        from odessus.microvm import doctor

        config = self._config()
        report = doctor(config)
        if not report.available:
            self.skipTest(
                "host cannot run Firecracker here: " + "; ".join(report.issues)
            )

        with tempfile.TemporaryDirectory() as directory:
            session_dir = Path(directory)
            evidence = EvidenceWriter(session_dir)
            executor = FirecrackerExecutor(config, session_dir)

            started_at = time.monotonic()
            try:
                launch = executor.start(evidence=evidence)
                elapsed = time.monotonic() - started_at

                self.assertTrue(launch.started)
                self.assertIsNotNone(launch.socket_path)
                self.assertGreater(elapsed, 0.0)
                events = (
                    evidence.events_path.read_text().splitlines()
                )
                kinds = [json.loads(line)["kind"] for line in events]
                self.assertIn("microvm_started", kinds)
            finally:
                executor.stop()

            self.assertIsNotNone(executor._process)
            self.assertIsNotNone(executor._process.poll())


if __name__ == "__main__":
    unittest.main()
