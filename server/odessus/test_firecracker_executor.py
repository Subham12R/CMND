import tempfile
import unittest
from pathlib import Path

from odessus.evidence import EvidenceWriter
from odessus.firecracker_api import FirecrackerResponse
from odessus.firecracker_executor import FirecrackerExecutor
from odessus.microvm import FirecrackerConfig, MicrovmDoctorReport


class FakeProcess:
    def __init__(self) -> None:
        self.terminated = False
        self.wait_calls: list[float | None] = []

    def poll(self) -> None:
        return None

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls.append(timeout)
        return 0


class FakeApiClient:
    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, object]]] = []

    def put(
        self,
        path: str,
        payload: dict[str, object],
    ) -> FirecrackerResponse:
        self.requests.append((path, payload))
        return FirecrackerResponse(status_code=204, body="")


class FirecrackerExecutorTests(unittest.TestCase):
    def test_unavailable_host_is_recorded_without_starting_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            evidence = EvidenceWriter(root / "evidence")
            calls: list[object] = []
            executor = FirecrackerExecutor(
                FirecrackerConfig(
                    binary=root / "firecracker",
                    kernel=root / "vmlinux",
                    rootfs=root / "rootfs.ext4",
                ),
                root / "session",
                doctor_fn=lambda config: MicrovmDoctorReport(
                    available=False,
                    issues=("/dev/kvm is unavailable",),
                ),
                process_factory=lambda *args, **kwargs: calls.append(args),
            )

            result = executor.start(evidence=evidence)

            self.assertFalse(result.started)
            self.assertEqual(result.issues, ("/dev/kvm is unavailable",))
            self.assertEqual(calls, [])
            self.assertIn(
                "microvm_blocked",
                evidence.events_path.read_text(),
            )

    def test_start_configures_firecracker_and_stop_terminates_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            process = FakeProcess()
            client = FakeApiClient()
            executor = FirecrackerExecutor(
                FirecrackerConfig(
                    binary=root / "firecracker",
                    kernel=root / "vmlinux",
                    rootfs=root / "rootfs.ext4",
                    vcpu_count=2,
                    memory_mib=512,
                ),
                root / "session",
                doctor_fn=lambda config: MicrovmDoctorReport(True, ()),
                process_factory=lambda *args, **kwargs: process,
                api_client_factory=lambda socket_path: client,
                socket_ready=lambda socket_path: True,
            )

            result = executor.start()

            self.assertTrue(result.started)
            self.assertEqual(
                [path for path, _ in client.requests],
                [
                    "/machine-config",
                    "/boot-source",
                    "/drives/rootfs",
                    "/actions",
                ],
            )
            self.assertEqual(
                client.requests[0][1],
                {"vcpu_count": 2, "mem_size_mib": 512, "smt": False},
            )
            self.assertEqual(
                client.requests[-1][1],
                {"action_type": "InstanceStart"},
            )

            executor.stop()

            self.assertTrue(process.terminated)
            self.assertEqual(process.wait_calls, [5.0])


if __name__ == "__main__":
    unittest.main()
