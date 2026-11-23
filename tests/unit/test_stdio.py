import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from dataclasses import replace
from unittest import mock
from pathlib import Path
from uuid import UUID

from odessus.control_plane import LaunchSessionResult
from odessus.host_capabilities import HostBackendReport
from odessus.control_store import (
    AgentCliProfileListResult,
    AgentCliProfileResult,
    ApprovalGrantResult,
    ApprovalRequestListResult,
    ApprovalRequestResult,
    ControlStoreHealth,
    ExtensionListResult,
    ExtensionResult,
    ManagedSessionListResult,
)
from odessus.extensions import ExtensionManifest
from odessus.models import (
    AgentCliProfile,
    AgentProfileReadiness,
    ApprovalGrant,
    ApprovalRequest,
    ApprovalStatus,
    Capability,
    ExecutionMode,
    IsolationMode,
    ManagedSession,
    ManagedSessionState,
    OutputCursor,
    OutputPage,
)
from odessus.profiles import DiscoveredExecutable, ProfileService
from odessus.router import RouterDecision, RouterUnavailable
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


class _Router:
    def __init__(self, decision):
        self.decision = decision
        self.model = "local-router"
        self.calls = []

    def available_models(self):
        return ("local-router", "alternate-router")

    def route(self, prompt, *, repository, candidates, model=None):
        self.calls.append((prompt, repository, candidates, model))
        return self.decision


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

    def list_agent_profiles(self):
        return AgentCliProfileListResult(
            available=True,
            profiles=tuple(self.profiles.values()),
        )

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


class _ApprovalStore(_Store):
    def __init__(self, request):
        super().__init__()
        self.request = request
        self.decisions = []
        self.profiles[request_session_profile_id] = AgentCliProfile(
            id=request_session_profile_id,
            display_name="pi",
            executable=Path("/opt/bin/pi"),
            version_argv=("--version",),
            launch_argv_template=("--print", "{prompt}"),
            readiness=AgentProfileReadiness.CONNECTED,
        )

    def list_pending_approvals(self, *, now):
        return ApprovalRequestListResult(available=True, requests=(self.request,))

    def get_approval_request(self, request_id):
        return ApprovalRequestResult(available=True, request=self.request)

    def approve_approval_request(self, grant):
        self.decisions.append(("approve", grant))
        return ApprovalGrantResult(available=True, grant=grant)

    def deny_approval_request(self, request_id, reason):
        self.decisions.append(("deny", request_id, reason))
        return ApprovalRequestResult(available=True, request=self.request)


request_session_id = UUID("6f3e4b7d-1f65-47f1-8d99-1c7b8a1d0a11")
request_session_profile_id = UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")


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

    def test_profiles_upgrade_legacy_generic_template_for_known_cli(self):
        service = ProfileService(which=lambda name: "/opt/bin/pi" if name == "pi" else None)
        store = _Store()
        profile = AgentCliProfile(
            id=service.draft(DiscoveredExecutable("pi", Path("/opt/bin/pi"))).id,
            display_name="pi",
            executable=Path("/opt/bin/pi"),
            version_argv=("--version",),
            launch_argv_template=("{prompt}",),
            readiness=AgentProfileReadiness.CONNECTED,
        )
        store.profiles[profile.id] = profile
        adapter = StdioAdapter(store, profile_service=service)

        response = adapter.handle(
            {"version": PROTOCOL_VERSION, "id": "1", "method": "profiles"}
        )

        self.assertEqual(response["result"]["status"], "ready")
        self.assertEqual(
            store.profiles[profile.id].launch_argv_template,
            ("--print", "{prompt}"),
        )

    def test_route_returns_a_local_router_decision_for_connected_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "pi"
            executable.write_text("#!/bin/sh\n", encoding="utf-8")
            executable.chmod(0o700)
            service = ProfileService(which=lambda name: str(executable) if name == "pi" else None)
            profile = service.draft(DiscoveredExecutable("pi", executable))
            profile = replace(profile, readiness=AgentProfileReadiness.CONNECTED)
            store = _Store()
            store.profiles[profile.id] = profile
            decision = RouterDecision(
                model="local-router",
                base_url="http://127.0.0.1:1234/v1",
                recommended_profile_id=str(profile.id),
                ranked_profile_ids=(str(profile.id),),
                rationale="Pi is the only connected profile.",
                confidence=0.5,
                eligible_profile_ids=(str(profile.id),),
                constraints=("connected_profiles_only", "router_is_advisory"),
            )
            router = _Router(decision)
            adapter = StdioAdapter(store, profile_service=service, router=router)

            response = adapter.handle({
                "version": PROTOCOL_VERSION,
                "id": "route",
                "method": "route",
                "params": {
                    "repository": str(Path.cwd()),
                    "prompt": "Inspect the repository.",
                    "model": "alternate-router",
                },
            })

            self.assertEqual(response["result"]["status"], "ready")
            self.assertEqual(response["result"]["profile"]["name"], "pi")
            self.assertEqual(response["result"]["decision"]["model"], "local-router")
            self.assertEqual(router.calls[0][0], "Inspect the repository.")
            self.assertEqual(router.calls[0][1], Path.cwd())
            self.assertEqual(router.calls[0][2][0].readiness, "connected")
            self.assertEqual(router.calls[0][3], "alternate-router")

    def test_router_models_exposes_local_models_and_active_default(self):
        adapter = StdioAdapter(_Store(), router=_Router(None))

        response = adapter.handle({
            "version": PROTOCOL_VERSION,
            "id": "router-models",
            "method": "router_models",
        })

        self.assertEqual(response["result"], {
            "status": "ready",
            "models": ["local-router", "alternate-router"],
            "active_model": "local-router",
        })

    def test_route_reports_router_unavailability_without_launching(self):
        service = ProfileService(which=lambda name: "/opt/bin/pi" if name == "pi" else None)
        profile = service.draft(DiscoveredExecutable("pi", Path("/opt/bin/pi")))
        profile = replace(profile, readiness=AgentProfileReadiness.CONNECTED)
        store = _Store()
        store.profiles[profile.id] = profile
        router = _Router(None)
        router.route = mock.Mock(side_effect=RouterUnavailable("LM Studio is not running"))
        adapter = StdioAdapter(store, profile_service=service, router=router)

        response = adapter.handle({
            "version": PROTOCOL_VERSION,
            "id": "route",
            "method": "route",
            "params": {
                "repository": str(Path.cwd()),
                "prompt": "Inspect the repository.",
            },
        })

        self.assertEqual(response["result"], {
            "status": "unavailable",
            "reason": "LM Studio is not running",
        })

    def test_route_excludes_stale_connected_profiles_from_router_candidates(self):
        service = ProfileService(which=lambda name: "/opt/bin/pi" if name == "pi" else None)
        profile = service.draft(DiscoveredExecutable("pi", Path("/opt/bin/pi")))
        profile = replace(profile, readiness=AgentProfileReadiness.CONNECTED)
        store = _Store()
        store.profiles[profile.id] = profile
        router = _Router(None)
        router.route = mock.Mock(side_effect=RouterUnavailable("no runnable connected profiles"))
        adapter = StdioAdapter(store, profile_service=service, router=router)

        response = adapter.handle({
            "version": PROTOCOL_VERSION,
            "id": "route-stale",
            "method": "route",
            "params": {
                "repository": str(Path.cwd()),
                "prompt": "Inspect the repository.",
            },
        })

        self.assertEqual(response["result"], {
            "status": "unavailable",
            "reason": "no runnable connected profiles",
        })
        self.assertEqual(router.route.call_args.kwargs["candidates"], ())

    def test_route_rejects_a_router_selection_that_is_not_connected(self):
        service = ProfileService(which=lambda name: "/opt/bin/pi" if name == "pi" else None)
        profile = service.draft(DiscoveredExecutable("pi", Path("/opt/bin/pi")))
        store = _Store()
        store.profiles[profile.id] = profile
        router = _Router(RouterDecision(
            model="local-router",
            base_url="http://127.0.0.1:1234/v1",
            recommended_profile_id=str(profile.id),
            ranked_profile_ids=(str(profile.id),),
            rationale="Pi is present.",
            confidence=0.5,
            eligible_profile_ids=(str(profile.id),),
            constraints=("connected_profiles_only", "router_is_advisory"),
        ))
        adapter = StdioAdapter(store, profile_service=service, router=router)

        response = adapter.handle({
            "version": PROTOCOL_VERSION,
            "id": "route-readiness",
            "method": "route",
            "params": {
                "repository": str(Path.cwd()),
                "prompt": "Inspect the repository.",
            },
        })

        self.assertEqual(response["result"], {
            "status": "unavailable",
            "reason": "router selected an ineligible profile",
        })

    def test_invalid_router_configuration_fails_closed_at_route_boundary(self):
        service = ProfileService(which=lambda name: "/opt/bin/pi" if name == "pi" else None)
        with mock.patch.dict(os.environ, {"ODESSUS_ROUTER_BASE_URL": "https://router.example"}):
            adapter = StdioAdapter(_Store(), profile_service=service)
            response = adapter.handle({
                "version": PROTOCOL_VERSION,
                "id": "route-config",
                "method": "route",
                "params": {
                    "repository": str(Path.cwd()),
                    "prompt": "Inspect the repository.",
                },
            })

        self.assertEqual(response["result"], {
            "status": "unavailable",
            "reason": "router base URL must point to the local machine",
        })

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
                "router_decision": {
                    "model": "local-router",
                    "recommended_profile_id": str(session.profile_id),
                    "ranked_profile_ids": [str(session.profile_id)],
                    "rationale": "Fixture profile is connected.",
                    "confidence": 0.5,
                },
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
        self.assertEqual(
            request.router_decision["recommended_profile_id"],
            str(session.profile_id),
        )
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

    def test_approvals_expose_agent_scope_reason_and_expiry(self):
        requested_at = datetime.now(timezone.utc)
        request = ApprovalRequest(
            id=UUID("e1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            session_id=request_session_id,
            capability=Capability.WORKSPACE_WRITE,
            scope={"paths": ["src/"]},
            justification="Update the requested implementation.",
            requested_at=requested_at,
            expires_at=requested_at + timedelta(minutes=5),
        )
        store = _ApprovalStore(request)
        response = StdioAdapter(store).handle({
            "version": PROTOCOL_VERSION,
            "id": "approvals",
            "method": "approvals",
        })

        approval = response["result"]["approvals"][0]
        self.assertEqual(approval["requesting_agent"], "pi")
        self.assertEqual(approval["capability"], "workspace_write")
        self.assertEqual(approval["scope"], {"paths": ["src/"]})
        self.assertEqual(approval["justification"], "Update the requested implementation.")
        self.assertTrue(approval["expires_at"])

    def test_approval_decision_is_one_use_and_session_scoped(self):
        requested_at = datetime.now(timezone.utc)
        request = ApprovalRequest(
            id=UUID("e1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            session_id=request_session_id,
            capability=Capability.SUBPROCESS,
            scope={"argv": ["/bin/true"]},
            justification="Run the harmless fixture.",
            requested_at=requested_at,
            expires_at=requested_at + timedelta(minutes=5),
        )
        store = _ApprovalStore(request)
        response = StdioAdapter(store).handle({
            "version": PROTOCOL_VERSION,
            "id": "approve",
            "method": "approval_decide",
            "params": {
                "request_id": str(request.id),
                "decision": "approve",
                "reason": "approved for the requested scope",
            },
        })

        self.assertEqual(response["result"]["status"], "ready")
        decision, grant = store.decisions[0]
        self.assertEqual(decision, "approve")
        self.assertEqual(grant.session_id, request.session_id)
        self.assertEqual(grant.scope, request.scope)
        self.assertTrue(grant.one_use)

    def test_extensions_register_and_list_through_the_typed_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "skill.md"
            source.write_text("fixture", encoding="utf-8")
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps({
                "id": "25c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6",
                "name": "fixture skill",
                "version": "1.0.0",
                "source_path": str(source),
                "kind": "skill",
                "compatible_profile_kinds": ["pi"],
            }), encoding="utf-8")

            class ExtensionStore(_Store):
                def __init__(self):
                    super().__init__()
                    self.extensions = []

                def list_extensions(self):
                    return ExtensionListResult(available=True, extensions=tuple(self.extensions))

                def save_extension(self, extension):
                    self.extensions.append(extension)
                    return ExtensionResult(available=True, extension=extension)

            store = ExtensionStore()
            adapter = StdioAdapter(store)
            registered = adapter.handle({
                "version": PROTOCOL_VERSION,
                "id": "register",
                "method": "extension_register",
                "params": {"manifest_path": str(manifest_path)},
            })
            listed = adapter.handle({
                "version": PROTOCOL_VERSION,
                "id": "extensions",
                "method": "extensions",
            })

        self.assertEqual(registered["result"]["status"], "ready")
        self.assertEqual(listed["result"]["extensions"][0]["name"], "fixture skill")
        self.assertEqual(listed["result"]["extensions"][0]["status"], "registered")

    def test_custom_profile_requires_explicit_tokenized_launch_template(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "custom-agent"
            executable.write_text("#!/bin/sh\n", encoding="utf-8")
            executable.chmod(0o700)
            service = ProfileService(
                which=lambda _name: None,
                runner=lambda argv, **kwargs: subprocess.CompletedProcess(argv, 0, "custom 1.0", ""),
            )
            store = _Store()
            adapter = StdioAdapter(store, profile_service=service)
            response = adapter.handle({
                "version": PROTOCOL_VERSION,
                "id": "custom",
                "method": "profile_custom",
                "params": {
                    "path": str(executable),
                    "launch_args": ["--print", "{prompt}"],
                },
            })
            profile_id = response["result"]["profile"]["id"]
            probed = adapter.handle({
                "version": PROTOCOL_VERSION,
                "id": "custom-probe",
                "method": "profile_probe",
                "params": {"profile_id": profile_id},
            })

        self.assertEqual(response["result"]["status"], "ready")
        self.assertEqual(
            response["result"]["profile"]["executable"],
            str(executable.resolve()),
        )
        self.assertEqual(response["result"]["profile"]["readiness"], "detected")
        self.assertEqual(probed["result"]["profile"]["readiness"], "executable_ready")
        profiles = adapter.handle({
            "version": PROTOCOL_VERSION,
            "id": "profiles",
            "method": "profiles",
        })
        self.assertEqual(profiles["result"]["profiles"][0]["name"], "custom-agent")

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


class SessionEvidenceTests(unittest.TestCase):
    def _adapter(self, evidence_directory):
        session = ManagedSession(
            id=UUID("6f3e4b7d-1f65-47f1-8d99-1c7b8a1d0a11"),
            profile_id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            repository=Path("/tmp/repository"),
            workspace=Path("/tmp/workspace"),
            prompt_digest="0" * 64,
            execution_mode=ExecutionMode.TRUSTED_HOST,
            isolation_mode=IsolationMode.TRUSTED_HOST,
            evidence_directory=evidence_directory,
            state=ManagedSessionState.COMPLETED,
        )
        return session, StdioAdapter(_Store(), control_plane=_SessionControlPlane(session))

    def _request(self, adapter, params):
        return adapter.handle({
            "version": PROTOCOL_VERSION,
            "id": "evidence",
            "method": "session_evidence",
            "params": params,
        })["result"]

    def test_reads_git_context_and_changes_with_bounds(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            (evidence / "git_context.json").write_text(json.dumps({
                "repo_root": "/secret/host/path",
                "head_commit": "abc123",
                "head_branch": "feature",
                "base_ref": "main",
                "dirty": True,
            }))
            (evidence / "source_changes.json").write_text(json.dumps({
                "modified": [".DS_Store", "src/app.py"],
                "meaningful": ["src/app.py"],
            }))
            (evidence / "changes.json").write_text(json.dumps({
                "added": ["new.py", 7],
                "removed": [],
                "modified": [f"f{i}.py" for i in range(150)],
                "root_before": "x",
            }))
            session, adapter = self._adapter(evidence)

            result = self._request(adapter, {"session_id": str(session.id)})

        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["git_context"], {
            "head_commit": "abc123",
            "head_branch": "feature",
            "base_ref": "main",
            "dirty": True,
        })
        self.assertEqual(result["changes"]["added"], ["new.py"])
        self.assertEqual(result["source_changes"], ["src/app.py"])
        self.assertEqual(len(result["changes"]["modified"]), 100)
        self.assertTrue(result["changes"]["truncated"])

    def test_missing_or_malformed_evidence_is_null(self):
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory)
            (evidence / "changes.json").write_text("{not json")
            session, adapter = self._adapter(evidence)

            result = self._request(adapter, {"session_id": str(session.id)})

        self.assertEqual(result["status"], "ready")
        self.assertIsNone(result["git_context"])
        self.assertIsNone(result["changes"])
        self.assertIsNone(result["source_changes"])

    def test_unknown_session_and_bad_params_are_blocked(self):
        session, adapter = self._adapter(Path("/nonexistent"))
        self.assertEqual(
            self._request(adapter, {"session_id": "00000000-0000-0000-0000-000000000000"})["reason"],
            "managed session not found",
        )
        self.assertEqual(self._request(adapter, {})["status"], "blocked")
        self.assertEqual(self._request(adapter, {"session_id": "nope"})["status"], "blocked")


class ProfileTruthTests(unittest.TestCase):
    def test_connected_profile_with_a_missing_executable_is_reported_unavailable(self):
        store = _Store()
        gone = AgentCliProfile(
            id=UUID("0b1c2d3e-aaaa-bbbb-cccc-111122223333"),
            display_name="claude",
            executable=Path("/nonexistent/claude-old/claude"),
            version_argv=("--version",),
            launch_argv_template=("--print", "{prompt}"),
            readiness=AgentProfileReadiness.CONNECTED,
        )
        store.profiles[gone.id] = gone
        adapter = StdioAdapter(store, profile_service=ProfileService(which=lambda name: None))

        profiles = adapter.handle({"version": PROTOCOL_VERSION, "id": "1", "method": "profiles"})["result"]["profiles"]

        self.assertEqual(profiles[0]["readiness"], "unavailable")
        self.assertTrue(profiles[0]["missing"])


class StreamLaunchTests(unittest.TestCase):
    def test_stream_template_only_replaces_default_templates(self):
        from odessus.profiles import AGENT_LAUNCH_ARGV_TEMPLATES

        def profile(name, template):
            return AgentCliProfile(
                id=UUID("0b1c2d3e-aaaa-bbbb-cccc-111122223333"),
                display_name=name,
                executable=Path("/opt/bin") / name,
                version_argv=("--version",),
                launch_argv_template=template,
                readiness=AgentProfileReadiness.CONNECTED,
            )

        workspace = Path("/tmp/ws")
        claude = profile("claude", AGENT_LAUNCH_ARGV_TEMPLATES["claude"])
        self.assertEqual(
            ProfileService.render_launch_argv(claude, prompt="hi", workspace=workspace, stream=True),
            ("/opt/bin/claude", "--print", "--output-format", "stream-json", "--verbose",
             "--include-partial-messages", "hi"),
        )
        self.assertEqual(
            ProfileService.render_launch_argv(claude, prompt="hi", workspace=workspace),
            ("/opt/bin/claude", "--print", "hi"),
        )
        custom = profile("claude", ("--my-flag", "{prompt}"))
        self.assertEqual(
            ProfileService.render_launch_argv(custom, prompt="hi", workspace=workspace, stream=True),
            ("/opt/bin/claude", "--my-flag", "hi"),
        )

    def test_session_launch_rejects_non_boolean_stream(self):
        adapter = StdioAdapter(_Store())
        result = adapter.handle({
            "version": PROTOCOL_VERSION,
            "id": "launch",
            "method": "session_launch",
            "params": {
                "profile_id": "0b1c2d3e-aaaa-bbbb-cccc-111122223333",
                "repository": "/tmp",
                "prompt": "hi",
                "trusted_host_confirmation": True,
                "stream": "yes",
            },
        })["result"]
        self.assertEqual(result, {"status": "blocked", "reason": "stream must be boolean"})

    def test_stream_flag_reaches_the_control_plane(self):
        session = _Store().list_managed_sessions().sessions[0]
        control_plane = _SessionControlPlane(session)
        adapter = StdioAdapter(_Store(), control_plane=control_plane)
        with tempfile.TemporaryDirectory() as repository:
            adapter.handle({
                "version": PROTOCOL_VERSION,
                "id": "launch",
                "method": "session_launch",
                "params": {
                    "profile_id": str(session.profile_id),
                    "repository": repository,
                    "prompt": "hi",
                    "trusted_host_confirmation": True,
                    "stream": True,
                },
            })
        request, confirmation = control_plane.launch_requests[0]
        self.assertTrue(request.stream)
        self.assertTrue(confirmation)


class _TerminalControlPlane:
    def __init__(self):
        self.writes = []
        self.resizes = []

    def shutdown(self):
        pass

    def read_terminal(self, session_id, offset, max_bytes, pane="0"):
        data = b"\x1b[1mhello\x1b[0m"[offset:]
        return data, offset + len(data), False

    def terminal_write(self, session_id, data, pane="0"):
        self.writes.append(data)
        return len(data)

    def terminal_resize(self, session_id, cols, rows, pane="0"):
        if cols < 20:
            raise ValueError("terminal size is out of range")
        self.resizes.append((cols, rows))


class TerminalMethodTests(unittest.TestCase):
    SESSION = "6f3e4b7d-1f65-47f1-8d99-1c7b8a1d0a11"

    def call(self, adapter, method, params):
        return adapter.handle({"version": PROTOCOL_VERSION, "id": "t", "method": method, "params": params})["result"]

    def test_read_write_resize_round_trip_as_base64(self):
        import base64
        plane = _TerminalControlPlane()
        adapter = StdioAdapter(_Store(), control_plane=plane)

        page = self.call(adapter, "terminal_read", {"session_id": self.SESSION, "cursor": 0})
        self.assertEqual(base64.b64decode(page["data"]), b"\x1b[1mhello\x1b[0m")
        self.assertEqual(page["cursor"], 13)

        written = self.call(adapter, "terminal_write", {"session_id": self.SESSION, "data": base64.b64encode(b"ls\r").decode()})
        self.assertEqual(written, {"status": "ready", "written": 3})
        self.assertEqual(plane.writes, [b"ls\r"])

        self.assertEqual(self.call(adapter, "terminal_resize", {"session_id": self.SESSION, "cols": 100, "rows": 30}), {"status": "ready"})
        self.assertEqual(self.call(adapter, "terminal_resize", {"session_id": self.SESSION, "cols": 5, "rows": 30})["status"], "blocked")

    def test_bad_input_is_blocked(self):
        adapter = StdioAdapter(_Store(), control_plane=_TerminalControlPlane())
        self.assertEqual(self.call(adapter, "terminal_write", {"session_id": self.SESSION, "data": "%%%"})["status"], "blocked")
        self.assertEqual(self.call(adapter, "terminal_read", {"session_id": self.SESSION, "cursor": -1})["status"], "blocked")
        self.assertEqual(self.call(adapter, "terminal_read", {"session_id": "nope", "cursor": 0})["status"], "blocked")


class _PaneControlPlane(_TerminalControlPlane):
    def __init__(self):
        super().__init__()
        self.joined = []
        self.closed = []

    def add_agent(self, session_id, profile_id, *, prompt, cols, rows, trusted_host_confirmation):
        self.joined.append((profile_id, prompt, cols, rows, trusted_host_confirmation))
        return LaunchSessionResult(status="running", pane="1")

    def close_agent(self, session_id, pane):
        if pane == "0":
            raise ValueError("stop the session to end its first agent")
        self.closed.append(pane)

    def session_panes(self, session_id):
        return [{"pane": "0", "name": "claude", "status": "working"}, {"pane": "1", "name": "codex", "status": "idle"}]


class MultiAgentMethodTests(TerminalMethodTests):
    def test_add_list_and_close_agents(self):
        plane = _PaneControlPlane()
        adapter = StdioAdapter(_Store(), control_plane=plane)
        joined = self.call(adapter, "session_add_agent", {
            "session_id": self.SESSION, "profile_id": "15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6",
            "trusted_host_confirmation": True, "cols": 90, "rows": 25,
        })
        self.assertEqual(joined, {"status": "running", "pane": "1"})
        self.assertEqual(plane.joined[0][1:], ("", 90, 25, True))
        panes = self.call(adapter, "session_panes", {"session_id": self.SESSION})
        self.assertEqual([p["status"] for p in panes["panes"]], ["working", "idle"])
        self.assertEqual(self.call(adapter, "session_close_agent", {"session_id": self.SESSION, "pane": "1"}), {"status": "ready"})
        self.assertEqual(self.call(adapter, "session_close_agent", {"session_id": self.SESSION, "pane": "0"})["status"], "blocked")
        self.assertEqual(self.call(adapter, "terminal_read", {"session_id": self.SESSION, "cursor": 0, "pane": "x"})["status"], "blocked")


class _PipelineRpcControlPlane(_PaneControlPlane):
    def __init__(self):
        super().__init__()
        self.closed_stages = []
        self.pipeline_calls = []
        self.deleted_sessions = []

    def delete_session(self, session_id):
        self.deleted_sessions.append(session_id)
        return ManagedSession(
            id=session_id,
            profile_id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            repository=Path("/tmp/repository"),
            workspace=Path("/tmp/workspace"),
            prompt_digest="0" * 64,
            execution_mode=ExecutionMode.TRUSTED_HOST,
            isolation_mode=IsolationMode.TRUSTED_HOST,
            evidence_directory=Path("/tmp/evidence"),
            state=ManagedSessionState.COMPLETED,
        )

    def close_stage(self, session_id, pane):
        self.closed_stages.append((session_id, pane))

    def get_session_memory(self, session_id):
        return {
            "version": 1,
            "session_id": str(session_id),
            "project": "Odessus",
            "objective": "Verify pipeline",
            "merkle_root": "abc123",
            "stage_history": [],
            "cumulative_diff": {"added": [], "modified": [], "removed": []},
            "error_provenance": {
                "has_error": False,
                "failed_stage": None,
                "culprit_paths": [],
                "culprit_chunk_hashes": [],
                "error_excerpt": "",
                "exit_code": 0,
            },
        }

    def launch_pipeline(
        self,
        repository,
        stages,
        *,
        objective,
        trusted_host_confirmation,
        interactive=False,
        cols=120,
        rows=32,
        timeout_seconds=1800.0,
        custom_needs=None,
    ):
        self.pipeline_calls.append((repository, list(stages), objective, trusted_host_confirmation))
        return LaunchSessionResult(status="running")


class PipelineAndPolicyRpcTests(TerminalMethodTests):
    def test_pipeline_stage_close_memory_and_policy_evaluate_rpcs(self):
        plane = _PipelineRpcControlPlane()
        store = _Store()
        store.save_agent_profile(
            AgentCliProfile(
                id=request_session_profile_id,
                display_name="claude",
                executable=Path("/opt/bin/claude"),
                version_argv=("--version",),
                launch_argv_template=("--print", "{prompt}"),
                readiness=AgentProfileReadiness.CONNECTED,
            )
        )
        adapter = StdioAdapter(store, control_plane=plane)

        closed = self.call(
            adapter,
            "session_stage_close",
            {"session_id": self.SESSION, "pane": "0"},
        )
        self.assertEqual(closed, {"status": "ready"})
        self.assertEqual(plane.closed_stages[0][1], "0")

        mem = self.call(adapter, "session_memory", {"session_id": self.SESSION})
        self.assertEqual(mem["status"], "ready")
        self.assertEqual(mem["memory"]["merkle_root"], "abc123")

        pipe = self.call(
            adapter,
            "session_launch_pipeline",
            {
                "repository": "/tmp",
                "stages": [
                    {"profile_id": "15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6", "prompt": "Plan"}
                ],
                "objective": "Build feature",
                "trusted_host_confirmation": True,
            },
        )
        self.assertEqual(pipe["status"], "running")
        self.assertEqual(len(plane.pipeline_calls), 1)

        evaluated = self.call(
            adapter,
            "policy_evaluate",
            {
                "prompt": "pip install requests and verify tests",
                "preset": "auto_route",
                "allow_hosts": ["api.example.com:443"],
            },
        )
        self.assertEqual(evaluated["status"], "ready")
        self.assertEqual(evaluated["work_kind"], "network_sync")
        self.assertIn("pypi.org:443", evaluated["suggested_hosts"])
        self.assertIn("api.example.com:443", evaluated["suggested_hosts"])

        iso = self.call(
            adapter,
            "isolation_options",
            {"profile_id": "15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"},
        )
        self.assertEqual(iso["status"], "ready")
        modes = [opt["mode"] for opt in iso["options"]]
        self.assertEqual(modes, ["trusted_host", "docker", "docker_sandbox"])

    def test_startup_reason_auto_recovers_and_store_start_rpc(self):
        store = _Store()
        adapter = StdioAdapter(
            store,
            control_plane=_PipelineRpcControlPlane(),
            startup_reason="PostgreSQL control store is unavailable",
        )
        health = self.call(adapter, "health", {})
        self.assertEqual(health["status"], "ready")
        self.assertTrue(store.initialized)

        started = self.call(adapter, "store_start", {})
        self.assertEqual(started["status"], "ready")

        class _DownStore(_Store):
            def health(self):
                return ControlStoreHealth(
                    available=False,
                    database="odessus",
                    reason="PostgreSQL control store is unavailable",
                )

        down_adapter = StdioAdapter(
            _DownStore(),
            control_plane=_PipelineRpcControlPlane(),
            startup_reason="PostgreSQL control store is unavailable",
        )
        with (
            mock.patch("odessus.stdio.shutil.which", return_value=None),
            mock.patch("odessus.stdio.Path.is_file", return_value=False),
        ):
            blocked = self.call(down_adapter, "store_start", {})
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("brew services start postgresql@17", blocked["reason"])

    def test_session_delete_rpc(self):
        plane = _PipelineRpcControlPlane()
        adapter = StdioAdapter(_Store(), control_plane=plane)
        result = self.call(adapter, "session_delete", {"session_id": self.SESSION})
        self.assertEqual(result, {"status": "ready", "session_id": self.SESSION})
        self.assertEqual(plane.deleted_sessions, [UUID(self.SESSION)])

        invalid = self.call(adapter, "session_delete", {"session_id": "not-a-uuid"})
        self.assertEqual(invalid["status"], "blocked")
