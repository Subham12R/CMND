import unittest
from pathlib import Path
from uuid import UUID

from odessus.models import (
    BackendKind,
    ExecutionTier,
    FileSystemAccess,
    NetworkAccess,
    RepositoryProfile,
    Sensitivity,
    TaskRequirements,
    AgentCliProfile,
    AgentProfileReadiness,
    ExecutionMode,
    IsolationMode,
)
from odessus.policy import decide, decide_trusted_host


def fixture_profile() -> RepositoryProfile:
    return RepositoryProfile(
        languages=("python",),
        repository_size_bytes=42,
    )


class PolicyTests(unittest.TestCase):
 
    def test_safe_read_only_task_uses_wasmtime(self):
        decision = decide(
            TaskRequirements(
                filesystem=FileSystemAccess.READ_ONLY,
                network=NetworkAccess.NONE,
            ),
            fixture_profile(),
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.TIER1)
        self.assertEqual(decision.selected_backend, BackendKind.WASMTIME)

    def test_shell_task_defaults_to_docker(self):
        decision = decide(
            TaskRequirements(shell=True),
            fixture_profile(),
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.TIER2)
        self.assertEqual(
            decision.selected_backend,
            BackendKind.DOCKER,
        )

    def test_unrestricted_network_is_blocked(self):
        decision = decide(
            TaskRequirements(network=NetworkAccess.UNRESTRICTED),
            fixture_profile(),
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.BLOCKED)
        self.assertEqual(decision.selected_backend, BackendKind.NONE)
        self.assertIn(
            "unrestricted network",
            decision.denied_capabilities,
        )

    def test_metadata_only_task_uses_host_tier(self):
        decision = decide(
            TaskRequirements(),
            fixture_profile(),
            metadata_only=True,
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.TIER0)
        self.assertEqual(decision.selected_backend, BackendKind.HOST)


def fixture_agent_profile() -> AgentCliProfile:
    return AgentCliProfile(
        id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
        display_name="Local Pi",
        executable=Path("/opt/homebrew/bin/pi"),
        version_argv=("--version",),
        launch_argv_template=("--print", "{prompt}"),
        readiness=AgentProfileReadiness.CONNECTED,
    )


class TrustedHostPolicyTests(unittest.TestCase):
    def test_connected_profile_with_acknowledgement_uses_explicit_trusted_host_mode(self):
        decision = decide_trusted_host(
            TaskRequirements(agent_cli=True, network=NetworkAccess.HOST_DEFAULT),
            fixture_agent_profile(),
            launch_acknowledged=True,
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.TRUSTED_HOST)
        self.assertEqual(decision.selected_backend, BackendKind.TRUSTED_HOST)
        self.assertEqual(decision.execution_mode, ExecutionMode.TRUSTED_HOST)
        self.assertEqual(decision.isolation_mode, IsolationMode.TRUSTED_HOST)

    def test_high_sensitivity_is_hard_denied_despite_acknowledgement(self):
        decision = decide_trusted_host(
            TaskRequirements(
                agent_cli=True,
                network=NetworkAccess.HOST_DEFAULT,
                sensitivity=Sensitivity.HIGH,
            ),
            fixture_agent_profile(),
            launch_acknowledged=True,
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.BLOCKED)
        self.assertIn("high sensitivity", decision.denied_capabilities)
        self.assertFalse(decision.approval_required)

    def test_missing_launch_acknowledgement_is_approval_gated(self):
        decision = decide_trusted_host(
            TaskRequirements(agent_cli=True, network=NetworkAccess.HOST_DEFAULT),
            fixture_agent_profile(),
            launch_acknowledged=False,
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.BLOCKED)
        self.assertTrue(decision.approval_required)
        self.assertIn("trusted-host launch acknowledgement", decision.denied_capabilities)


class Tier2BackendSelectionTests(unittest.TestCase):
    def test_tier2_prefers_docker_when_available(self):
        decision = decide(
            TaskRequirements(shell=True),
            fixture_profile(),
            available_tier2_backends=(BackendKind.FIRECRACKER, BackendKind.DOCKER),
        )

        self.assertEqual(decision.selected_backend, BackendKind.DOCKER)

    def test_allowlisted_network_prefers_docker_sandbox_microvm_over_container(self):
        decision = decide(
            TaskRequirements(shell=True, network=NetworkAccess.ALLOWLISTED),
            fixture_profile(),
            available_tier2_backends=(BackendKind.DOCKER, BackendKind.DOCKER_SANDBOX),
        )

        self.assertEqual(decision.selected_backend, BackendKind.DOCKER_SANDBOX)
        self.assertEqual(decision.isolation_mode, IsolationMode.DOCKER_SANDBOX)

    def test_offline_task_never_prefers_docker_sandbox(self):
        decision = decide(
            TaskRequirements(shell=True, network=NetworkAccess.NONE),
            fixture_profile(),
            available_tier2_backends=(BackendKind.DOCKER, BackendKind.DOCKER_SANDBOX),
        )

        self.assertEqual(decision.selected_backend, BackendKind.DOCKER)

    def test_docker_sandbox_alone_cannot_serve_an_offline_task_via_fallback_label(self):
        decision = decide(
            TaskRequirements(shell=True, network=NetworkAccess.NONE),
            fixture_profile(),
            available_tier2_backends=(BackendKind.DOCKER_SANDBOX,),
        )

        self.assertNotEqual(decision.selected_backend, BackendKind.DOCKER_SANDBOX)

    def test_high_sensitivity_never_routes_to_unproven_docker_sandbox(self):
        decision = decide(
            TaskRequirements(
                shell=True,
                network=NetworkAccess.ALLOWLISTED,
                sensitivity=Sensitivity.HIGH,
            ),
            fixture_profile(),
            approval_granted=True,
            available_tier2_backends=(BackendKind.DOCKER_SANDBOX, BackendKind.DOCKER),
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.BLOCKED)

    def test_high_sensitivity_prefers_apple_virtualization_on_mac(self):
        decision = decide(
            TaskRequirements(
                shell=True,
                sensitivity=Sensitivity.HIGH,
            ),
            RepositoryProfile(),
            approval_granted=True,
            available_tier2_backends=(
                BackendKind.DOCKER,
                BackendKind.FIRECRACKER,
                BackendKind.APPLE_VIRTUALIZATION,
            ),
        )

        self.assertEqual(decision.selected_backend, BackendKind.APPLE_VIRTUALIZATION)
        self.assertEqual(decision.isolation_mode, IsolationMode.APPLE_VIRTUALIZATION)

    def test_retired_firecracker_is_never_selected_for_high_sensitivity(self):
        decision = decide(
            TaskRequirements(
                shell=True,
                sensitivity=Sensitivity.HIGH,
            ),
            fixture_profile(),
            approval_granted=True,
            available_tier2_backends=(BackendKind.FIRECRACKER, BackendKind.DOCKER),
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.BLOCKED)
        self.assertEqual(decision.selected_backend, BackendKind.NONE)

    def test_high_sensitivity_blocked_when_only_docker_available(self):
        decision = decide(
            TaskRequirements(
                shell=True,
                sensitivity=Sensitivity.HIGH,
            ),
            fixture_profile(),
            approval_granted=True,
            available_tier2_backends=(BackendKind.DOCKER,),
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.BLOCKED)
        self.assertIn("strong isolation", " ".join(decision.reasons))

    def test_high_sensitivity_uses_hyperv_after_stronger_vm_backends(self):
        decision = decide(
            TaskRequirements(shell=True, sensitivity=Sensitivity.HIGH),
            fixture_profile(),
            approval_granted=True,
            available_tier2_backends=(BackendKind.DOCKER, BackendKind.HYPERV),
        )

        self.assertEqual(decision.selected_backend, BackendKind.HYPERV)
        self.assertEqual(decision.isolation_mode, IsolationMode.HYPERV)

    def test_normal_tier2_uses_available_vm_when_docker_is_missing(self):
        decision = decide(
            TaskRequirements(shell=True),
            fixture_profile(),
            available_tier2_backends=(BackendKind.HYPERV,),
        )

        self.assertEqual(decision.selected_backend, BackendKind.HYPERV)

    def test_tier2_blocks_when_no_backend_is_available(self):
        decision = decide(
            TaskRequirements(shell=True),
            fixture_profile(),
            available_tier2_backends=(),
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.BLOCKED)
        self.assertIn("backend", " ".join(decision.denied_capabilities))

    def test_default_without_availability_is_docker_not_retired_firecracker(self):
        decision = decide(TaskRequirements(shell=True), fixture_profile())

        self.assertEqual(decision.selected_backend, BackendKind.DOCKER)

    def test_retired_firecracker_is_ignored_when_reported_available(self):
        decision = decide(
            TaskRequirements(shell=True),
            fixture_profile(),
            available_tier2_backends=(BackendKind.FIRECRACKER,),
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.BLOCKED)


if __name__ == "__main__":
    unittest.main()
