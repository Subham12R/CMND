import unittest


from odessus.models import (
    BackendKind,
    ExecutionTier,
    FileSystemAccess,
    NetworkAccess,
    RepositoryProfile,
    TaskRequirements,
)
from odessus.policy import decide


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

    def test_shell_task_uses_firecracker(self):
        decision = decide(
            TaskRequirements(shell=True),
            fixture_profile(),
        )

        self.assertEqual(decision.selected_tier, ExecutionTier.TIER2)
        self.assertEqual(
            decision.selected_backend,
            BackendKind.FIRECRACKER,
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

    
if __name__ == "__main__":
    unittest.main()
