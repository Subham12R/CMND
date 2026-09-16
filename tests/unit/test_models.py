import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from odessus.models import (
    FileSystemAccess,
    NetworkAccess,
    Sensitivity,
    TaskRequirements,
    EstimatedRuntime,
    RepositoryProfile,
    BackendKind,
    ExecutionTier,
    PolicyDecision,
    OperationKind,
    ExecutionRequest,
    CapabilityReport,
    ExecutionResult,
    AgentCliProfile,
    AgentProfileReadiness,
    ApprovalGrant,
    ApprovalRequest,
    ApprovalStatus,
    Capability,
    ManagedSession,
    ManagedSessionState,
    ExecutionMode,
    IsolationMode,
    OutputCursor,
    OutputPage,
    transition_session_state,
)




class PolicyDecisionTests(unittest.TestCase):
    def test_wasmtime_decision_is_explicit(self):
        decision = PolicyDecision(
            selected_tier=ExecutionTier.TIER1,
            selected_backend=BackendKind.WASMTIME,
            reasons=("read-only task", "no network"),
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.TIER1)
        self.assertEqual(decision.selected_backend, BackendKind.WASMTIME)
        self.assertEqual(
            decision.reasons,
            ("read-only task", "no network"),
        )

    def test_blocked_decision_records_denied_capability(self):
        decision = PolicyDecision(
            selected_tier=ExecutionTier.BLOCKED,
            selected_backend=BackendKind.NONE,
            denied_capabilities=("unrestricted network",),
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.BLOCKED)
        self.assertEqual(
            decision.denied_capabilities,
            ("unrestricted network",),
        )


class RepositoryProfileTests(unittest.TestCase):
    def test_default_profile_is_empty_and_short(self):
        profile = RepositoryProfile()

        profile.validate()

        self.assertEqual(profile.languages, ())
        self.assertEqual(profile.lockfiles, ())
        self.assertEqual(
            profile.estimated_runtime,
            EstimatedRuntime.SHORT,
        )

    def test_negative_repository_size_is_invalid(self):
        profile = RepositoryProfile(repository_size_bytes=-1)

        with self.assertRaises(ValueError):
            profile.validate()

class TaskRequirementsTests(unittest.TestCase):
    def test_defaults_are_safe(self):
        requirements = TaskRequirements()

        requirements.validate()

        self.assertEqual(
            requirements.filesystem,
            FileSystemAccess.READ_ONLY,
        )
        self.assertEqual(requirements.network, NetworkAccess.NONE)
        self.assertEqual(requirements.sensitivity, Sensitivity.LOW)
        self.assertFalse(requirements.shell)
        self.assertFalse(requirements.native_processes)

    def test_zero_duration_is_invalid(self):
        requirements = TaskRequirements(max_duration_seconds=0)

        with self.assertRaises(ValueError):
            requirements.validate()

    def test_zero_memory_is_invalid(self):
        requirements = TaskRequirements(max_memory_mb=0)

        with self.assertRaises(ValueError):
            requirements.validate()
class AgentCliProfileTests(unittest.TestCase):
    def test_connected_profile_uses_absolute_executable_and_tokenized_template(self):
        profile = AgentCliProfile(
            id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            display_name="Local Pi",
            executable=Path("/opt/homebrew/bin/pi"),
            version_argv=("--version",),
            launch_argv_template=("--print", "{prompt}"),
            readiness=AgentProfileReadiness.CONNECTED,
        )

        profile.validate()

        self.assertEqual(profile.readiness, AgentProfileReadiness.CONNECTED)
        self.assertEqual(profile.launch_argv_template[-1], "{prompt}")

    def test_profile_rejects_relative_executable_and_unknown_placeholder(self):
        relative = AgentCliProfile(
            id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            display_name="Local Pi",
            executable=Path("pi"),
            version_argv=("--version",),
            launch_argv_template=("--print", "{prompt}"),
        )
        unknown_placeholder = AgentCliProfile(
            id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            display_name="Local Pi",
            executable=Path("/opt/homebrew/bin/pi"),
            version_argv=("--version",),
            launch_argv_template=("--print", "{token}"),
        )
        templated_version_probe = AgentCliProfile(
            id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            display_name="Local Pi",
            executable=Path("/opt/homebrew/bin/pi"),
            version_argv=("--format={prompt}",),
            launch_argv_template=("--print", "{prompt}"),
        )

        with self.assertRaisesRegex(ValueError, "absolute"):
            relative.validate()
        with self.assertRaisesRegex(ValueError, "placeholder"):
            unknown_placeholder.validate()
        with self.assertRaisesRegex(ValueError, "version_argv"):
            templated_version_probe.validate()


class ManagedSessionStateTests(unittest.TestCase):
    def test_queued_session_can_start_then_wait_for_and_resume_from_approval(self):
        running = transition_session_state(
            ManagedSessionState.QUEUED,
            ManagedSessionState.RUNNING,
        )
        pending = transition_session_state(
            running,
            ManagedSessionState.APPROVAL_PENDING,
        )
        resumed = transition_session_state(
            pending,
            ManagedSessionState.RUNNING,
        )

        self.assertEqual(resumed, ManagedSessionState.RUNNING)

    def test_trusted_host_session_requires_truthful_execution_and_isolation_modes(self):
        session = ManagedSession(
            id=UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            profile_id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            repository=Path("/tmp/repository"),
            workspace=Path("/tmp/workspace"),
            prompt_digest="a" * 64,
            execution_mode=ExecutionMode.TRUSTED_HOST,
            isolation_mode=IsolationMode.TRUSTED_HOST,
            evidence_directory=Path("/tmp/evidence"),
        )

        session.validate()

        self.assertEqual(session.state, ManagedSessionState.QUEUED)

    def test_local_windows_isolation_modes_are_valid_for_isolated_sessions(self):
        for isolation_mode in (IsolationMode.HYPERV, IsolationMode.WSL2):
            session = ManagedSession(
                id=UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
                profile_id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
                repository=Path("/tmp/repository"),
                workspace=Path("/tmp/workspace"),
                prompt_digest="a" * 64,
                execution_mode=ExecutionMode.ISOLATED,
                isolation_mode=isolation_mode,
                evidence_directory=Path("/tmp/evidence"),
            )

            session.validate()

    def test_output_cursor_and_page_are_bounded_typed_values(self):
        cursor = OutputCursor(stdout=12, stderr=4)
        page = OutputPage(
            session_id=UUID("e1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            stdout="fixture output\n",
            stderr="",
            cursor=cursor,
            complete=False,
            output_truncated=False,
        )

        page.validate()

        self.assertEqual(page.cursor.stdout, 12)
        self.assertFalse(page.complete)
        with self.assertRaisesRegex(ValueError, "non-negative"):
            OutputCursor(stdout=-1).validate()

    def test_terminal_and_cancelled_sessions_cannot_be_resurrected(self):
        with self.assertRaisesRegex(ValueError, "invalid session transition"):
            transition_session_state(
                ManagedSessionState.CANCELLED,
                ManagedSessionState.RUNNING,
            )
        with self.assertRaisesRegex(ValueError, "invalid session transition"):
            transition_session_state(
                ManagedSessionState.COMPLETED,
                ManagedSessionState.APPROVAL_PENDING,
            )


class ApprovalContractTests(unittest.TestCase):
    def test_pending_request_and_one_use_grant_are_explicitly_bounded(self):
        requested_at = datetime(2026, 8, 27, 12, tzinfo=timezone.utc)
        request = ApprovalRequest(
            id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            session_id=UUID("a1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            capability=Capability.WORKSPACE_WRITE,
            scope={"paths": ["src/"]},
            justification="Update the requested implementation file.",
            requested_at=requested_at,
            expires_at=requested_at + timedelta(minutes=5),
        )
        grant = ApprovalGrant(
            id=UUID("b1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            request_id=request.id,
            session_id=request.session_id,
            scope=request.scope,
            expires_at=request.expires_at,
            decision_at=requested_at + timedelta(seconds=1),
        )

        request.validate()
        grant.validate()

        self.assertEqual(request.status, ApprovalStatus.PENDING)
        self.assertTrue(grant.one_use)
        self.assertFalse(request.is_expired(requested_at))

    def test_request_rejects_expiry_longer_than_five_minutes(self):
        requested_at = datetime(2026, 8, 27, 12, tzinfo=timezone.utc)
        request = ApprovalRequest(
            id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            session_id=UUID("a1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            capability=Capability.SUBPROCESS,
            scope={"argv": ["git", "status"]},
            justification="Inspect the repository state.",
            requested_at=requested_at,
            expires_at=requested_at + timedelta(minutes=6),
        )

        with self.assertRaisesRegex(ValueError, "five minutes"):
            request.validate()


class ExecutorContractTests(unittest.TestCase):
    def test_run_command_operation_exists(self):
        self.assertEqual(OperationKind.RUN_COMMAND.value, "run_command")

    def test_execution_request_carries_argv_and_artifacts(self):
        request = ExecutionRequest(
            operation=OperationKind.RUN_COMMAND,
            relative_path="",
            argv=("bash", "-c", "make test"),
            artifact_paths=("reports/",),
        )

        self.assertEqual(request.argv, ("bash", "-c", "make test"))
        self.assertEqual(request.artifact_paths, ("reports/",))

    def test_inspect_file_defaults_are_empty(self):
        request = ExecutionRequest(
            operation=OperationKind.INSPECT_FILE,
            relative_path="src/app.py",
        )

        self.assertEqual(request.argv, ())
        self.assertEqual(request.artifact_paths, ())

    def test_capability_report_unsupported_reasons(self):
        report = CapabilityReport(
            supported=False,
            reasons=("op not granted",),
        )

        self.assertFalse(report.supported)
        self.assertEqual(report.reasons, ("op not granted",))

    def test_execution_result_statuses(self):
        ok = ExecutionResult(status="succeeded", value=7)

        self.assertEqual(ok.status, "succeeded")
        self.assertEqual(ok.value, 7)


if __name__ == "__main__":
    unittest.main()
