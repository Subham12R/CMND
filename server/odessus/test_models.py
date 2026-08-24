import unittest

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
class ExecutorContractTests(unittest.TestCase):
    def test_execution_request_defaults(self):
        request = ExecutionRequest(
            operation=OperationKind.INSPECT_FILE,
            relative_path="src/app.py",
        )

        self.assertEqual(request.operation.value, "inspect_file")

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
