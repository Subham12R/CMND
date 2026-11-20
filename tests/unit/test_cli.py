import json
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest import mock

from odessus.apple_virtualization import (
    AppleVirtualizationConfig,
    AppleVirtualizationReport,
)
from odessus.cli import main
from odessus.container_runtime import ContainerRuntimeKind, ContainerRuntimeReport
from odessus.control_store import (
    AgentCliProfileResult,
    ManagedSessionListResult,
    ManagedSessionResult,
)
from odessus.host_capabilities import HostBackendReport
from odessus.images import DockerImage, DockerImageError
from odessus.local_backends import LocalBackendStartupReport
from odessus.microvm import MicrovmDoctorReport
from odessus.models import (
    CapabilityReport,
    ExecutionResult,
    IsolationMode,
    ManagedSessionState,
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


class _AgentCliStore:
    def __init__(self):
        self.profiles = {}
        self.sessions = {}

    def initialize(self):
        return type("Schema", (), {"available": True, "reason": None})()

    def get_agent_profile(self, profile_id):
        return AgentCliProfileResult(
            available=True,
            profile=self.profiles.get(profile_id),
        )

    def save_agent_profile(self, profile):
        self.profiles[profile.id] = profile
        return AgentCliProfileResult(available=True, profile=profile)

    def reserve_managed_session(self, session, *, max_active_sessions):
        if sum(
            item.state
            in {
                ManagedSessionState.QUEUED,
                ManagedSessionState.RUNNING,
            }
            for item in self.sessions.values()
        ) >= max_active_sessions:
            return ManagedSessionResult(
                available=True,
                reason="session capacity reached",
            )
        self.sessions[session.id] = session
        return ManagedSessionResult(available=True, session=session)

    def mark_managed_session_running(self, session_id, *, process_id):
        self.sessions[session_id] = replace(
            self.sessions[session_id],
            state=ManagedSessionState.RUNNING,
            process_id=process_id,
        )
        return ManagedSessionResult(available=True)

    def finish_managed_session(self, session_id, *, state):
        current = self.sessions[session_id]
        if current.state == ManagedSessionState.CANCELLED:
            return ManagedSessionResult(
                available=True,
                reason="managed session is not finishable",
            )
        self.sessions[session_id] = replace(current, state=state, process_id=None)
        return ManagedSessionResult(available=True)

    def cancel_managed_session(self, session_id):
        self.sessions[session_id] = replace(
            self.sessions[session_id],
            state=ManagedSessionState.CANCELLED,
            process_id=None,
        )
        return ManagedSessionResult(available=True)

    def list_managed_sessions(self):
        return ManagedSessionListResult(
            available=True,
            sessions=tuple(self.sessions.values()),
        )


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


class AgentCommandTests(unittest.TestCase):
    def test_agent_run_requires_ack_before_version_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "clot"
            executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            executable.chmod(0o700)

            with mock.patch(
                "odessus.cli.ProfileService.probe",
                side_effect=AssertionError("probe should be gated"),
            ) as probe:
                code, out = run_cli(
                    [
                        "agent",
                        "run",
                        "--executable",
                        str(executable),
                        "--launch-arg=--print",
                        "--launch-arg={prompt}",
                        "--repository",
                        str(DEMO_REPO),
                        "--prompt",
                        "probe",
                        "--json",
                    ]
                )

        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["status"], "blocked")
        probe.assert_not_called()

    def test_agent_run_uses_real_supervisor_and_streams_a_custom_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executable = root / "clot"
            executable.write_text(
                "#!/bin/sh\n"
                "if [ \"$1\" = \"--version\" ]; then\n"
                "  printf 'clot 1.0\\n'\n"
                "  exit 0\n"
                "fi\n"
                "printf 'agent output\\n'\n"
                "printf 'prompt=%s\\n' \"$2\"\n",
                encoding="utf-8",
            )
            executable.chmod(0o700)
            store = _AgentCliStore()
            sessions_root = root / "sessions"

            with mock.patch("odessus.cli.default_store", return_value=store):
                code, out = run_cli(
                    [
                        "agent",
                        "run",
                        "--executable",
                        str(executable),
                        "--launch-arg=--print",
                        "--launch-arg={prompt}",
                        "--repository",
                        str(DEMO_REPO),
                        "--prompt",
                        "prove the real path",
                        "--confirm-trusted-host",
                        "--sessions-root",
                        str(sessions_root),
                        "--poll-ms",
                        "10",
                        "--json",
                    ]
                )
            document = json.loads(out)
            captured_stdout = Path(document["evidence"]["stdout"]).read_text(
                encoding="utf-8"
            )

        self.assertEqual(code, 0)
        document = json.loads(out)
        self.assertEqual(document["status"], "completed")
        self.assertEqual(document["isolation_mode"], "trusted_host")
        self.assertTrue(document["result"]["original_unchanged"])
        self.assertIn("agent output", captured_stdout)
        self.assertEqual(document["profile"]["name"], "clot")
        self.assertEqual(
            document["profile"]["launch_argv_template"],
            ["--print", "{prompt}"],
        )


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
        self.assertEqual(doc["selected_backend"], "docker")
        self.assertEqual(doc["execution_mode"], "isolated")
        self.assertEqual(doc["isolation_mode"], "docker")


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

    def test_run_passes_explicit_docker_network_options(self):
        captured = {}

        class _FakeFactory:
            def __call__(self, workspace_root, requirements, **kwargs):
                captured.update(kwargs)
                return self

            def can_run(self, request):
                return CapabilityReport(True, ())

            def execute(self, request, evidence=None):
                return ExecutionResult("succeeded")

        with mock.patch("odessus.cli.DockerExecutor", _FakeFactory()):
            code, out = run_cli(
                [
                    "run",
                    "--repository",
                    str(DEMO_REPO),
                    "--task",
                    str(TASKS / "agent_cli.json"),
                    "--image",
                    "ubuntu@sha256:" + "a" * 64,
                    "--allow-host",
                    "api.example.com:443",
                    "--egress-proxy-binary",
                    "/opt/odessus-egress-proxy",
                    "--json",
                ]
            )

        self.assertEqual(code, 0)
        self.assertEqual(captured["image"], "ubuntu@sha256:" + "a" * 64)
        self.assertEqual(captured["allowlist"].values, ("api.example.com:443",))
        self.assertEqual(
            captured["egress_proxy_binary"],
            Path("/opt/odessus-egress-proxy"),
        )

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


class SandboxDoctorCliTests(unittest.TestCase):
    def test_missing_sbx_is_truthful_exit_two(self):
        from odessus.docker_sandbox_executor import SandboxReport

        with mock.patch(
            "odessus.cli.sbx_doctor",
            return_value=SandboxReport(False, ("sbx is not installed",)),
        ):
            code, out = run_cli(["sandbox", "doctor", "--json"])

        self.assertEqual(code, 2)
        doc = json.loads(out)
        self.assertFalse(doc["available"])
        self.assertEqual(doc["isolation"], "docker_sandbox")
        self.assertIn("not installed", doc["issues"][0])

    def test_ready_sbx_exits_zero(self):
        from odessus.docker_sandbox_executor import SandboxReport

        with mock.patch("odessus.cli.sbx_doctor", return_value=SandboxReport(True)):
            code, out = run_cli(["sandbox", "doctor", "--json"])

        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["available"])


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

    def test_microvm_doctor_exposes_the_shared_host_backend_report(self):
        host_report = HostBackendReport(
            mode=IsolationMode.FIRECRACKER,
            host_system="Linux",
            architecture="x86_64",
            ready=False,
            issues=("/dev/kvm is unavailable",),
        )
        with mock.patch("odessus.cli.host_backend", return_value=host_report):
            code, out = run_cli(["microvm", "doctor", "--json"])

        doc = json.loads(out)
        self.assertEqual(code, 2)
        self.assertEqual(doc["host_backend"]["mode"], "firecracker")
        self.assertEqual(doc["host_backend"]["issues"], list(host_report.issues))

class AppleVirtualizationCliTests(unittest.TestCase):
    def test_doctor_distinguishes_host_capability_from_executor_readiness(self):
        code, out = run_cli(["virtualization", "doctor", "--json"])

        self.assertEqual(code, 2)
        doc = json.loads(out)
        self.assertTrue(doc["host_capable"])
        self.assertFalse(doc["executor_available"])
        self.assertEqual(doc["architecture"], "arm64")

    def test_virtualization_doctor_accepts_explicit_asset_flags(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            helper = root / "helper"
            kernel = root / "Image"
            rootfs = root / "rootfs.ext4"
            for path in (helper, kernel, rootfs):
                path.write_text("fixture", encoding="utf-8")
            helper.chmod(0o755)
            with mock.patch(
                "odessus.cli.apple_virtualization_doctor",
                return_value=AppleVirtualizationReport(
                    host_capable=True,
                    executor_available=True,
                    architecture="arm64",
                ),
            ) as doctor:
                code, out = run_cli(
                    [
                        "virtualization",
                        "doctor",
                        "--executor",
                        str(helper),
                        "--kernel",
                        str(kernel),
                        "--rootfs",
                        str(rootfs),
                        "--json",
                    ]
                )

        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["executor_available"])
        doctor.assert_called_once()

    def test_run_high_sensitivity_uses_ready_apple_executor(self):
        class FakeAppleExecutor:
            def __init__(self, workspace, requirements, config):
                self.workspace = workspace
                self.requirements = requirements
                self.config = config

            def can_run(self, request):
                return CapabilityReport(True, ())

            def execute(self, request, evidence=None):
                return ExecutionResult("succeeded")

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            task = root / "high.json"
            task.write_text(
                json.dumps(
                    {
                        "filesystem": "read_only",
                        "network": "none",
                        "shell": True,
                        "sensitivity": "high",
                    }
                ),
                encoding="utf-8",
            )
            config = AppleVirtualizationConfig(
                root / "helper",
                root / "Image",
                root / "rootfs.ext4",
            )
            report = AppleVirtualizationReport(
                host_capable=True,
                executor_available=True,
                architecture="arm64",
            )
            with (
                mock.patch(
                    "odessus.cli.load_apple_virtualization_config",
                    return_value=(config, ()),
                    create=True,
                ),
                mock.patch(
                    "odessus.cli.apple_virtualization_doctor",
                    return_value=report,
                ),
                mock.patch(
                    "odessus.cli.AppleVirtualizationExecutor",
                    FakeAppleExecutor,
                    create=True,
                ),
            ):
                code, out = run_cli(
                    [
                        "run",
                        "--repository",
                        str(DEMO_REPO),
                        "--task",
                        str(task),
                        "--approve-high",
                        "--exec",
                        "--json",
                        "--",
                        "true",
                    ]
                )

        self.assertEqual(code, 0)
        document = json.loads(out)
        self.assertEqual(
            document["decision"]["selected_backend"],
            "apple_virtualization",
        )
        self.assertEqual(document["result"]["status"], "succeeded")


class TuiCommandTests(unittest.TestCase):
    def _startup_report(self):
        return LocalBackendStartupReport(
            container_runtime=ContainerRuntimeReport(
                available=True,
                kind=ContainerRuntimeKind.ORBSTACK,
                docker_prefix=("docker", "--context", "orbstack"),
            ),
            host_backend=HostBackendReport(
                mode=IsolationMode.APPLE_VIRTUALIZATION,
                host_system="Darwin",
                architecture="arm64",
                ready=False,
                issues=("executor unavailable",),
            ),
        )

    def test_tui_is_blocked_when_bun_is_missing(self):
        with mock.patch("odessus.cli.shutil.which", return_value=None):
            code = main(["tui"])

        self.assertEqual(code, 2)

    def test_tui_reports_a_start_failure_without_traceback(self):
        with (
            mock.patch("odessus.cli.shutil.which", return_value="/opt/bin/bun"),
            mock.patch(
                "odessus.cli.prepare_local_backends",
                return_value=self._startup_report(),
            ),
            mock.patch("odessus.cli.subprocess.run", side_effect=OSError),
        ):
            code = main(["tui"])

        self.assertEqual(code, 2)

    def test_tui_launches_bun_with_fixed_argv(self):
        completed = mock.Mock(returncode=0)
        which = lambda name: "/opt/bin/bun" if name == "bun" else "/opt/bin/odessus"
        with (
            mock.patch("odessus.cli.shutil.which", side_effect=which),
            mock.patch(
                "odessus.cli.prepare_local_backends",
                return_value=self._startup_report(),
            ),
            mock.patch("odessus.cli.subprocess.run", return_value=completed) as run,
        ):
            code = main(["tui"])

        self.assertEqual(code, 0)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["/opt/bin/bun", "run", "start"])
        self.assertEqual(run.call_args.kwargs["check"], False)
        self.assertTrue(run.call_args.kwargs["env"]["ODESSUS_REPOSITORY"])
        self.assertEqual(
            run.call_args.kwargs["env"]["ODESSUS_TUI_ADAPTER"],
            "/opt/bin/odessus",
        )

    def test_tui_auto_start_requests_local_backend_startup(self):
        completed = mock.Mock(returncode=0)
        with (
            mock.patch("odessus.cli.shutil.which", side_effect=lambda name: "/opt/bin/" + name),
            mock.patch(
                "odessus.cli.prepare_local_backends",
                return_value=self._startup_report(),
            ) as prepare,
            mock.patch("odessus.cli.subprocess.run", return_value=completed),
        ):
            code = main(["tui", "--auto-start-backends"])

        self.assertEqual(code, 0)
        prepare.assert_called_once_with(auto_start=True)

    def test_backend_doctor_reports_local_readiness(self):
        report = self._startup_report()
        with mock.patch(
            "odessus.cli.prepare_local_backends",
            return_value=report,
        ) as prepare:
            code, out = run_cli(["backends", "doctor", "--json"])

        self.assertEqual(code, 0)
        prepare.assert_called_once_with(auto_start=False)
        document = json.loads(out)
        self.assertTrue(document["ready"])
        self.assertEqual(document["container_runtime"]["runtime"], "orbstack")
        self.assertEqual(document["host_backend"]["mode"], "apple_virtualization")


class DockerPinCliTests(unittest.TestCase):
    def test_pin_resolves_local_digest_without_pull(self):
        report = ContainerRuntimeReport(
            available=True,
            kind=ContainerRuntimeKind.ORBSTACK,
            docker_prefix=("docker", "--context", "orbstack"),
        )
        image = DockerImage("ubuntu", "sha256:" + "a" * 64)
        with (
            mock.patch("odessus.cli.docker_doctor", return_value=report),
            mock.patch("odessus.cli.resolve_docker_image", return_value=image) as resolve,
        ):
            code, out = run_cli(
                ["docker", "pin", "--image", "ubuntu:24.04", "--json"]
            )

        self.assertEqual(code, 0)
        document = json.loads(out)
        self.assertEqual(document["image"], image.reference)
        self.assertEqual(document["runtime"], "orbstack")
        resolve.assert_called_once_with(
            "ubuntu:24.04",
            docker_prefix=("docker", "--context", "orbstack"),
        )

    def test_pin_blocks_when_image_is_not_local(self):
        report = ContainerRuntimeReport(
            available=True,
            kind=ContainerRuntimeKind.ORBSTACK,
            docker_prefix=("docker", "--context", "orbstack"),
        )
        with (
            mock.patch("odessus.cli.docker_doctor", return_value=report),
            mock.patch(
                "odessus.cli.resolve_docker_image",
                side_effect=DockerImageError("image is not present locally"),
            ),
        ):
            code, out = run_cli(
                ["docker", "pin", "--image", "ubuntu:24.04", "--json"]
            )

        self.assertEqual(code, 2)
        document = json.loads(out)
        self.assertIn("not present", document["error"])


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
