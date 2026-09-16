import io
import json
import subprocess
import tempfile
import unittest
from dataclasses import replace
from unittest import mock
from pathlib import Path
from uuid import UUID

from odessus.control_plane import LaunchSessionResult
from odessus.host_capabilities import HostBackendReport
from odessus.control_store import (
    AgentCliProfileResult,
    ApprovalRequestListResult,
    ControlStoreHealth,
    ManagedSessionListResult,
)
from odessus.models import (
    ExecutionMode,
    IsolationMode,
    ManagedSession,
    ManagedSessionState,
    OutputCursor,
    OutputPage,
)
from odessus.profiles import DiscoveredExecutable, ProfileService
from odessus.stdio import PROTOCOL_VERSION, StdioAdapter, serve_stdio


class _SessionControlPlane:
    def __init__(self, session):
        self.session = session
        self.launch_requests = []
        self.cancel_requests = []

    def shutdown(self):
        pass

    def list_sessions(self):
        return (self.session,)

    def launch_session(self, request, *, trusted_host_confirmation):
        self.launch_requests.append((request, trusted_host_confirmation))
        return LaunchSessionResult(status="running", session=self.session)

    def read_session_output(self, session_id, cursor):
        return OutputPage(
            session_id=session_id,
            stdout="fixture live output\n",
            stderr="",
            cursor=OutputCursor(stdout=20, stderr=0),
            complete=False,
            output_truncated=False,
        )

    def cancel_session(self, session_id, reason):
        self.cancel_requests.append((session_id, reason))
        return replace(
            self.session,
            state=ManagedSessionState.CANCELLED,
            process_id=None,
        )


class _Store:
    def __init__(self):
        self.initialized = False
        self.profiles = {}

    def initialize(self):
        self.initialized = True
        return type("Schema", (), {"available": True, "reason": None})()

    def get_agent_profile(self, profile_id):
        return AgentCliProfileResult(
            available=True,
            profile=self.profiles.get(profile_id),
        )

    def save_agent_profile(self, profile):
        self.profiles[profile.id] = profile
        return AgentCliProfileResult(available=True, profile=profile)

    def health(self):
        return ControlStoreHealth(
            available=True,
            database="odessus",
            vector_version="0.8.6",
        )

    def list_managed_sessions(self):
        return ManagedSessionListResult(
            available=True,
            sessions=(
                ManagedSession(
                    id=UUID("6f3e4b7d-1f65-47f1-8d99-1c7b8a1d0a11"),
                    profile_id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
                    repository=Path("/tmp/repository"),
                    workspace=Path("/tmp/workspace"),
                    prompt_digest="0" * 64,
                    execution_mode=ExecutionMode.TRUSTED_HOST,
                    isolation_mode=IsolationMode.TRUSTED_HOST,
                    evidence_directory=Path("/tmp/evidence"),
                    state=ManagedSessionState.RUNNING,
                ),
            ),
        )

    def list_pending_approvals(self, *, now):
        self.now = now
        return ApprovalRequestListResult(available=True, requests=(object(),))


class StdioAdapterTests(unittest.TestCase):
    def test_stats_reports_session_counts_mcp_and_token_placeholders(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".claude.json").write_text(
                json.dumps({"mcpServers": {"github": {}, "context7": {}}})
            )
            (home / ".codex").mkdir()
            (home / ".codex" / "config.toml").write_text(
                '[mcp_servers.node_repl]\ncommand = "node"\n'
            )
            (home / ".pi" / "agent").mkdir(parents=True)
            (home / ".pi" / "agent" / "mcp-cache.json").write_text(
                json.dumps({"servers": {"github": {}}})
            )

            adapter = StdioAdapter(_Store())
            response = adapter.handle(
                {"version": PROTOCOL_VERSION, "id": "1", "method": "stats"}
            )
            mcp = adapter._mcp_servers(home=home)

        self.assertTrue(response["ok"])
        self.assertEqual(response["result"]["status"], "ready")
        self.assertEqual(response["result"]["sessions"], {"running": 1})
        self.assertEqual(response["result"]["tokens"], {"out": None, "in": None})
        self.assertEqual(mcp["servers"], {"claude": 2, "codex": 1, "pi": 1})
        self.assertEqual(mcp["issues"], [])

    def test_mcp_servers_counts_unreadable_config_as_zero_with_issue(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".claude.json").write_text("{not json")
            adapter = StdioAdapter(_Store())
            mcp = adapter._mcp_servers(home=home)

        self.assertEqual(mcp["servers"], {"claude": 0, "codex": 0, "pi": 0})
        self.assertEqual(len(mcp["issues"]), 1)
        self.assertIn("claude", mcp["issues"][0])

    def test_overview_returns_backend_owned_counts(self):
        adapter = StdioAdapter(_Store())

        response = adapter.handle(
            {"version": PROTOCOL_VERSION, "id": "1", "method": "overview"}
        )

        self.assertTrue(response["ok"])
        self.assertEqual(response["result"]["status"], "ready")
        self.assertEqual(response["result"]["active_sessions"], 1)
        self.assertEqual(response["result"]["max_sessions"], 4)
        self.assertEqual(response["result"]["pending_approvals"], 1)

    def test_overview_exposes_shared_host_backend_readiness(self):
        report = HostBackendReport(
            mode=IsolationMode.HYPERV,
            host_system="Windows",
            architecture="AMD64",
            ready=False,
            issues=("Hyper-V is disabled",),
        )
        with mock.patch("odessus.control_plane.detect_host_backend", return_value=report):
            response = StdioAdapter(_Store()).handle(
                {"version": PROTOCOL_VERSION, "id": "1", "method": "overview"}
            )

        self.assertEqual(response["result"]["host_backend"]["mode"], "hyperv")
        self.assertEqual(
            response["result"]["host_backend"]["issues"],
            ["Hyper-V is disabled"],
        )

    def test_overview_keeps_named_apple_readiness_reason(self):
        report = HostBackendReport(
            mode=IsolationMode.APPLE_VIRTUALIZATION,
            host_system="Darwin",
            architecture="arm64",
            ready=False,
            issues=("Apple Virtualization rootfs is missing",),
        )
        with mock.patch("odessus.control_plane.detect_host_backend", return_value=report):
            response = StdioAdapter(_Store()).handle(
                {"version": PROTOCOL_VERSION, "id": "1", "method": "overview"}
            )

        self.assertEqual(
            response["result"]["host_backend"]["issues"],
            ["Apple Virtualization rootfs is missing"],
        )

    def test_profiles_exposes_only_known_path_discoveries(self):
        service = ProfileService(
            which=lambda name: {
                "pi": "/opt/bin/pi",
                "claude": "/opt/bin/claude",
            }.get(name)
        )
        adapter = StdioAdapter(_Store(), profile_service=service)

        response = adapter.handle(
            {"version": PROTOCOL_VERSION, "id": "1", "method": "profiles"}
        )

        profiles = response["result"]["profiles"]
        self.assertEqual(response["result"]["status"], "ready")
        self.assertEqual([profile["name"] for profile in profiles], ["pi", "claude"])
        self.assertEqual(profiles[0]["executable"], "/opt/bin/pi")
        self.assertEqual(profiles[0]["readiness"], "detected")
        self.assertTrue(profiles[0]["id"])

    def test_probe_then_explicit_connect_persists_readiness(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "agent"
            executable.write_text("#!/bin/sh\\n", encoding="utf-8")
            executable.chmod(0o700)
            service = ProfileService(
                which=lambda name: str(executable) if name == "pi" else None,
                runner=lambda argv, **kwargs: subprocess.CompletedProcess(
                    argv, 0, "agent 1.0\\n", ""
                ),
            )
            store = _Store()
            adapter = StdioAdapter(store, profile_service=service)
            profile_id = str(service.draft(DiscoveredExecutable("pi", executable)).id)

            probed = adapter.handle({
                "version": PROTOCOL_VERSION,
                "id": "probe",
                "method": "profile_probe",
                "params": {"profile_id": profile_id},
            })
            denied = adapter.handle({
                "version": PROTOCOL_VERSION,
                "id": "connect-denied",
                "method": "profile_connect",
                "params": {
                    "profile_id": profile_id,
                    "operator_confirmation": False,
                },
            })
            connected = adapter.handle({
                "version": PROTOCOL_VERSION,
                "id": "connect",
                "method": "profile_connect",
                "params": {
                    "profile_id": profile_id,
                    "operator_confirmation": True,
                },
            })

        self.assertEqual(probed["result"]["profile"]["readiness"], "executable_ready")
        self.assertEqual(denied["result"]["status"], "blocked")
        self.assertIn("confirmation", denied["result"]["reason"])
        self.assertEqual(connected["result"]["profile"]["readiness"], "connected")
        self.assertEqual(store.profiles[next(iter(store.profiles))].readiness.value, "connected")

    def test_session_launch_and_cancel_use_typed_backend_requests(self):
        session = ManagedSession(
            id=UUID("6f3e4b7d-1f65-47f1-8d99-1c7b8a1d0a11"),
            profile_id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            repository=Path("/tmp/repository"),
            workspace=Path("/tmp/workspace"),
            prompt_digest="0" * 64,
            execution_mode=ExecutionMode.TRUSTED_HOST,
            isolation_mode=IsolationMode.TRUSTED_HOST,
            evidence_directory=Path("/tmp/evidence"),
            state=ManagedSessionState.RUNNING,
            process_id=4321,
        )
        control_plane = _SessionControlPlane(session)
        adapter = StdioAdapter(_Store(), control_plane=control_plane)
        launch = adapter.handle({
            "version": PROTOCOL_VERSION,
            "id": "launch",
            "method": "session_launch",
            "params": {
                "profile_id": str(session.profile_id),
                "repository": "/tmp/repository",
                "prompt": "Run the fixture.",
                "trusted_host_confirmation": True,
            },
        })
        cancel = adapter.handle({
            "version": PROTOCOL_VERSION,
            "id": "cancel",
            "method": "session_cancel",
            "params": {
                "session_id": str(session.id),
                "reason": "operator request",
            },
        })

        self.assertEqual(launch["result"]["status"], "running")
        self.assertEqual(launch["result"]["session"]["isolation_mode"], "trusted_host")
        request, acknowledgement = control_plane.launch_requests[0]
        self.assertEqual(request.requirements.network.value, "host_default")
        self.assertTrue(request.requirements.agent_cli)
        self.assertTrue(acknowledgement)
        self.assertEqual(cancel["result"]["status"], "ready")
        self.assertEqual(control_plane.cancel_requests, [(session.id, "operator request")])

    def test_session_output_uses_a_typed_cursor_and_bounded_page(self):
        session = ManagedSession(
            id=UUID("6f3e4b7d-1f65-47f1-8d99-1c7b8a1d0a11"),
            profile_id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            repository=Path("/tmp/repository"),
            workspace=Path("/tmp/workspace"),
            prompt_digest="0" * 64,
            execution_mode=ExecutionMode.TRUSTED_HOST,
            isolation_mode=IsolationMode.TRUSTED_HOST,
            evidence_directory=Path("/tmp/evidence"),
            state=ManagedSessionState.RUNNING,
            process_id=4321,
        )
        adapter = StdioAdapter(_Store(), control_plane=_SessionControlPlane(session))

        response = adapter.handle({
            "version": PROTOCOL_VERSION,
            "id": "output",
            "method": "read_session_output",
            "params": {
                "session_id": str(session.id),
                "cursor": {"stdout": 0, "stderr": 0},
            },
        })

        self.assertEqual(response["result"]["status"], "ready")
        self.assertEqual(response["result"]["stdout"], "fixture live output\n")
        self.assertEqual(response["result"]["cursor"], {"stdout": 20, "stderr": 0})
        self.assertFalse(response["result"]["complete"])

    def test_invalid_request_is_structured_and_unknown_method_is_rejected(self):
        adapter = StdioAdapter(_Store())

        invalid = adapter.handle({"version": 99, "id": "1", "method": "ping"})
        unknown = adapter.handle(
            {"version": PROTOCOL_VERSION, "id": "2", "method": "missing"}
        )

        self.assertFalse(invalid["ok"])
        self.assertEqual(invalid["error"]["code"], "unsupported_version")
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["error"]["code"], "unknown_method")

    def test_stdio_emits_one_response_per_input_and_continues_after_bad_json(self):
        input_stream = io.StringIO(
            '{"version": 1, "id": "a", "method": "ping"}\n'
            "not-json\n"
            '{"version": 1, "id": "b", "method": "health"}\n'
        )
        output_stream = io.StringIO()
        store = _Store()

        exit_code = serve_stdio(
            store=store, input_stream=input_stream, output_stream=output_stream
        )

        self.assertEqual(exit_code, 0)
        self.assertTrue(store.initialized)
        responses = [json.loads(line) for line in output_stream.getvalue().splitlines()]
        self.assertEqual(len(responses), 3)
        self.assertEqual(responses[0]["result"]["protocol_version"], 1)
        self.assertEqual(responses[1]["error"]["code"], "invalid_json")
        self.assertTrue(responses[2]["ok"])

    def test_oversized_line_is_rejected_without_dispatch(self):
        adapter = StdioAdapter(_Store())
        response = adapter.handle_line("x" * 65_537)

        self.assertFalse(response["ok"])
        self.assertEqual(response["error"]["code"], "request_too_large")


if __name__ == "__main__":
    unittest.main()
