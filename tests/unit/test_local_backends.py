import subprocess
import unittest

from odessus.container_runtime import ContainerRuntimeKind, ContainerRuntimeReport
from odessus.host_capabilities import HostBackendReport
from odessus.local_backends import prepare_local_backends
from odessus.models import IsolationMode


HOST_REPORT = HostBackendReport(
    mode=IsolationMode.APPLE_VIRTUALIZATION,
    host_system="Darwin",
    architecture="arm64",
    ready=False,
    issues=("Apple Virtualization executor is not installed",),
)


def runtime_report(available: bool) -> ContainerRuntimeReport:
    return ContainerRuntimeReport(
        available=available,
        kind=ContainerRuntimeKind.ORBSTACK if available else None,
        docker_prefix=("docker", "--context", "orbstack") if available else (),
        server_version="27.0.0" if available else None,
        issues=() if available else ("no reachable Docker-compatible daemon",),
    )


class _Runner:
    def __init__(self, *, start_returncode=0):
        self.start_returncode = start_returncode
        self.calls: list[list[str]] = []

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        if argv == ["orbctl", "status"]:
            return subprocess.CompletedProcess(argv, 1, "Stopped\n", "")
        if argv == ["orbctl", "start"]:
            return subprocess.CompletedProcess(
                argv, self.start_returncode, "", "start failed"
            )
        raise AssertionError(f"unexpected startup command: {argv}")


class LocalBackendStartupTests(unittest.TestCase):
    def test_probe_does_not_start_orbstack_by_default(self):
        runner = _Runner()
        reports = []

        report = prepare_local_backends(
            auto_start=False,
            runner=runner,
            which=lambda name: "/bin/" + name,
            runtime_probe=lambda **kwargs: reports.append(kwargs)
            or runtime_report(False),
            host_probe=lambda: HOST_REPORT,
        )

        self.assertFalse(report.orbstack_started)
        self.assertEqual(len(reports), 1)
        self.assertNotIn(["orbctl", "start"], runner.calls)
        self.assertEqual(report.host_backend, HOST_REPORT)

    def test_opt_in_start_reprobes_orbstack(self):
        runner = _Runner()
        probe_count = 0

        def runtime_probe(**kwargs):
            nonlocal probe_count
            probe_count += 1
            return runtime_report(probe_count > 1)

        report = prepare_local_backends(
            auto_start=True,
            runner=runner,
            which=lambda name: "/bin/" + name,
            runtime_probe=runtime_probe,
            host_probe=lambda: HOST_REPORT,
        )

        self.assertTrue(report.orbstack_started)
        self.assertTrue(report.container_runtime.available)
        self.assertEqual(probe_count, 2)
        self.assertIn(["orbctl", "start"], runner.calls)

    def test_start_failure_is_reported_without_claiming_readiness(self):
        runner = _Runner(start_returncode=1)
        report = prepare_local_backends(
            auto_start=True,
            runner=runner,
            which=lambda name: "/bin/" + name,
            runtime_probe=lambda **kwargs: runtime_report(False),
            host_probe=lambda: HOST_REPORT,
        )

        self.assertFalse(report.orbstack_started)
        self.assertFalse(report.container_runtime.available)
        self.assertIn("auto-start failed", " ".join(report.issues).lower())


if __name__ == "__main__":
    unittest.main()
