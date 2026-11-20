import subprocess
import unittest

from odessus.container_runtime import (
    ContainerRuntimeKind,
    resolve_container_runtime,
)


class _Runner:
    def __init__(self, outcomes):
        self.outcomes = outcomes
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append(argv)
        key = tuple(argv)
        return self.outcomes.get(
            key,
            subprocess.CompletedProcess(argv, 1, "", "unavailable"),
        )


class ContainerRuntimeTests(unittest.TestCase):
    def test_prefers_running_orbstack_without_changing_global_context(self):
        runner = _Runner({
            ("orbctl", "status"): subprocess.CompletedProcess([], 0, "Running\n", ""),
            ("docker", "--context", "orbstack", "info", "--format", "{{.ServerVersion}}"): subprocess.CompletedProcess([], 0, "27.0.0\n", ""),
        })

        report = resolve_container_runtime(runner=runner, which=lambda name: f"/bin/{name}")

        self.assertTrue(report.available)
        self.assertEqual(report.kind, ContainerRuntimeKind.ORBSTACK)
        self.assertEqual(report.docker_prefix, ("docker", "--context", "orbstack"))
        self.assertFalse(any("use" in call for call in runner.calls))

    def test_falls_back_to_active_docker_context_when_orbstack_is_stopped(self):
        runner = _Runner({
            ("orbctl", "status"): subprocess.CompletedProcess([], 0, "Stopped\n", ""),
            ("docker", "context", "show"): subprocess.CompletedProcess([], 0, "desktop-linux\n", ""),
            ("docker", "info", "--format", "{{.ServerVersion}}"): subprocess.CompletedProcess([], 0, "27.1.0\n", ""),
        })

        report = resolve_container_runtime(runner=runner, which=lambda name: f"/bin/{name}")

        self.assertTrue(report.available)
        self.assertEqual(report.kind, ContainerRuntimeKind.DOCKER_DESKTOP)
        self.assertEqual(report.docker_prefix, ("docker",))

    def test_tries_other_contexts_when_the_active_one_is_down(self):
        runner = _Runner({
            ("orbctl", "status"): subprocess.CompletedProcess([], 0, "Stopped\n", ""),
            ("docker", "context", "show"): subprocess.CompletedProcess([], 0, "orbstack\n", ""),
            ("docker", "context", "ls", "--format", "{{.Name}}"): subprocess.CompletedProcess(
                [], 0, "default\norbstack *\ncolima\n", ""),
            ("docker", "--context", "colima", "info", "--format", "{{.ServerVersion}}"): subprocess.CompletedProcess(
                [], 0, "26.1.0\n", ""),
        })

        report = resolve_container_runtime(runner=runner, which=lambda name: f"/bin/{name}")

        self.assertTrue(report.available)
        self.assertEqual(report.docker_prefix, ("docker", "--context", "colima"))
        self.assertEqual(report.kind, ContainerRuntimeKind.DOCKER_COMPATIBLE)
        self.assertNotIn(["docker", "context", "use", "colima"], runner.calls)

    def test_reports_named_unavailable_state(self):
        report = resolve_container_runtime(
            runner=_Runner({}),
            which=lambda name: None,
        )

        self.assertFalse(report.available)
        self.assertIn("Docker CLI", report.issues[0])


if __name__ == "__main__":
    unittest.main()
