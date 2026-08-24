import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from odessus.cli import main


REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO_REPO = REPO_ROOT / "tests" / "fixtures" / "demo_repo"
TASKS = REPO_ROOT / "tests" / "fixtures" / "tasks"


def run_cli(args):
    output = StringIO()
    with redirect_stdout(output):
        code = main(args)
    return code, output.getvalue()


class CliTests(unittest.TestCase):
    def test_microvm_doctor_reports_unavailable_as_json(self):
        output = StringIO()

        with redirect_stdout(output):
            exit_code = main(
                [
                    "microvm",
                    "doctor",
                    "--binary",
                    "/missing/firecracker",
                    "--kernel",
                    "/missing/vmlinux",
                    "--rootfs",
                    "/missing/rootfs.ext4",
                    "--json",
                ]
            )

        report = json.loads(output.getvalue())

        self.assertEqual(exit_code, 2)
        self.assertFalse(report["available"])
        self.assertIn(
            "Firecracker binary is missing",
            report["issues"],
        )
class ProfileCommandTests(unittest.TestCase):
    def test_profile_json_matches_fixture_signals(self):
        code, out = run_cli(["profile", str(DEMO_REPO), "--json"])

        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertIn("javascript", doc["languages"])
        self.assertTrue(doc["native_dependencies"])
        self.assertEqual(doc["test_runner"], "vitest")


class DecideCommandTests(unittest.TestCase):
    def test_decide_native_test_task_selects_tier2(self):
        code, out = run_cli(
            [
                "decide",
                "--repository",
                str(DEMO_REPO),
                "--task",
                str(TASKS / "native_test.json"),
                "--json",
            ]
        )

        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertEqual(doc["selected_tier"], "tier2")
        self.assertEqual(doc["selected_backend"], "firecracker")


class WasmProbeTests(unittest.TestCase):
    def test_probe_read_only_task_succeeds_with_checksum(self):
        code, out = run_cli(
            [
                "wasm",
                "probe",
                "--repository",
                str(DEMO_REPO),
                "--task",
                str(TASKS / "read_only.json"),
                "--path",
                "package.json",
                "--json",
            ]
        )

        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertEqual(doc["decision"]["selected_tier"], "tier1")
        self.assertEqual(doc["result"]["status"], "succeeded")
        self.assertTrue(doc["result"]["value"].startswith("sha256:"))


if __name__ == "__main__":
    unittest.main()
