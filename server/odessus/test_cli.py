import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from odessus.cli import main
from odessus.microvm import MicrovmDoctorReport
from odessus.models import (
    CapabilityReport,
    ExecutionResult,
    OperationKind,
)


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

class RunCommandTests(unittest.TestCase):
    def test_run_read_only_task_end_to_end(self):
        code, out = run_cli(
            [
                "run",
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
        self.assertTrue(doc["original_unchanged"])
        self.assertEqual(doc["cleanup_status"], "clean")

    def test_run_agent_cli_task_executes_in_docker_when_available(self):
        class _FakeFactory:
            def __call__(self, workspace_root, requirements, env=None):
                return self

            def can_run(self, request):
                return CapabilityReport(True, ())

            def execute(self, request, evidence=None):
                return ExecutionResult("succeeded", value="sha256:abc")

        with mock.patch("odessus.cli.DockerExecutor", _FakeFactory()):
            code, out = run_cli(
                [
                    "run",
                    "--repository",
                    str(DEMO_REPO),
                    "--task",
                    str(TASKS / "agent_cli.json"),
                    "--json",
                ]
            )

        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertEqual(doc["decision"]["selected_tier"], "tier2")
        self.assertEqual(doc["decision"]["selected_backend"], "docker")
        self.assertEqual(doc["result"]["status"], "succeeded")

    def test_run_agent_cli_blocked_when_docker_refuses(self):
        class _RefusingFactory:
            def __call__(self, workspace_root, requirements, env=None):
                return self

            def can_run(self, request):
                return CapabilityReport(
                    False,
                    ("docker daemon is not reachable",),
                )

            def execute(self, request, evidence=None):
                return ExecutionResult(
                    "blocked",
                    error="docker daemon is not reachable",
                )

        with mock.patch("odessus.cli.DockerExecutor", _RefusingFactory()):
            code, out = run_cli(
                [
                    "run",
                    "--repository",
                    str(DEMO_REPO),
                    "--task",
                    str(TASKS / "agent_cli.json"),
                    "--json",
                ]
            )

        # Rule 6 visible to agents: blocked, never silently downgraded.
        self.assertEqual(code, 2)
        doc = json.loads(out)
        self.assertEqual(doc["decision"]["selected_backend"], "docker")
        self.assertEqual(doc["result"]["status"], "blocked")
        self.assertIn("docker", doc["result"]["error"].lower())

    def test_run_invalid_task_structured_error_no_traceback(self):
        code, out = run_cli(
            [
                "run",
                "--repository",
                str(DEMO_REPO),
                "--task",
                str(TASKS / "unknown_key.json"),
                "--json",
            ]
        )

        self.assertEqual(code, 3)
        doc = json.loads(out)
        self.assertEqual(doc["error"]["code"], "invalid_task")
        self.assertTrue(doc["error"]["details"])

class ExecCommandTests(unittest.TestCase):
    def test_run_exec_passes_argv_to_backend(self):
        captured = {}

        class _FakeFactory:
            def __call__(self, workspace_root, requirements, env=None):
                return self

            def can_run(self, request):
                return CapabilityReport(True, ())

            def execute(self, request, evidence=None):
                captured["argv"] = request.argv
                captured["operation"] = request.operation
                return ExecutionResult("succeeded")

        with mock.patch("odessus.cli.DockerExecutor", _FakeFactory()):
            code, out = run_cli(
                [
                    "run",
                    "--repository",
                    str(DEMO_REPO),
                    "--task",
                    str(TASKS / "native_test.json"),
                    "--exec",
                    "--",
                    "bash",
                    "-c",
                    "echo hi",
                ]
            )

        self.assertEqual(code, 0)
        self.assertEqual(captured["operation"], OperationKind.RUN_COMMAND)
        self.assertEqual(captured["argv"], ("bash", "-c", "echo hi"))

    def test_run_exec_without_declared_capability_is_invalid(self):
        code, out = run_cli(
            [
                "run",
                "--repository",
                str(DEMO_REPO),
                "--task",
                str(TASKS / "read_only.json"),
                "--exec",
                "--",
                "bash",
                "-c",
                "echo hi",
            ]
        )

        self.assertEqual(code, 3)
        doc = json.loads(out)
        self.assertEqual(doc["error"]["code"], "invalid_task")
        self.assertIn("shell", doc["error"]["details"][0])

    def test_run_exec_flag_without_command_is_invalid(self):
        code, out = run_cli(
            [
                "run",
                "--repository",
                str(DEMO_REPO),
                "--task",
                str(TASKS / "agent_cli.json"),
                "--exec",
                "--json",
            ]
        )

        self.assertEqual(code, 3)
        doc = json.loads(out)
        self.assertEqual(doc["error"]["code"], "invalid_task")


if __name__ == "__main__":
    unittest.main()


class SecretCliTests(unittest.TestCase):
    def test_missing_secret_key_is_structured_error(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Path(directory) / "secrets.env"
            store.write_text("OTHER=1\n", encoding="utf-8")
            store.chmod(0o600)

            code, out = run_cli(
                [
                    "run",
                    "--repository",
                    str(DEMO_REPO),
                    "--task",
                    str(TASKS / "native_test.json"),
                    "--secrets-file",
                    str(store),
                    "--secret",
                    "ANTHROPIC_API_KEY",
                    "--exec",
                    "--",
                    "true",
                ]
            )

        self.assertEqual(code, 3)
        doc = json.loads(out)
        self.assertEqual(doc["error"]["code"], "secrets_error")
        self.assertIn("ANTHROPIC_API_KEY", doc["error"]["details"][0])


class SchemaCommandTests(unittest.TestCase):
    def test_schema_task_prints_parseable_schema(self):
        code, out = run_cli(["schema", "task"])

        self.assertEqual(code, 0)
        schema = json.loads(out)
        self.assertEqual(
            schema["properties"]["filesystem"]["enum"][0],
            "read_only",
        )

    def test_bare_doctor_diagnoses_host_without_assets(self):
        code, out = run_cli(["microvm", "doctor", "--json"])

        doc = json.loads(out)
        self.assertEqual(code, 2)
        # Host verdict comes first; absent asset paths are reported as such.
        self.assertIn("asset not provided", " ".join(doc["issues"]))

class DockerDoctorCliTests(unittest.TestCase):
    def test_unreachable_daemon_is_truthful_exit_two(self):
        with mock.patch(
            "odessus.cli.docker_doctor",
            return_value=MicrovmDoctorReport(
                available=False,
                issues=("Docker daemon is not reachable",),
            ),
        ):
            code, out = run_cli(["docker", "doctor", "--json"])

        self.assertEqual(code, 2)
        doc = json.loads(out)
        self.assertFalse(doc["available"])
        self.assertIn("daemon", doc["issues"][0])


if __name__ == "__main__":
    unittest.main()
