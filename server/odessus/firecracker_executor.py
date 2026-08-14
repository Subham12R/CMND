from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from odessus.evidence import EvidenceWriter
from odessus.firecracker_api import FirecrackerApiClient
from odessus.microvm import FirecrackerConfig, MicrovmDoctorReport, doctor


class FirecrackerProcess(Protocol):
    def poll(self) -> int | None: ...

    def terminate(self) -> None: ...

    def wait(self, timeout: float | None = None) -> int: ...


class FirecrackerLaunchError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class FirecrackerLaunchResult:
    started: bool
    socket_path: Path | None = None
    issues: tuple[str, ...] = ()


class FirecrackerExecutor:
    def __init__(
        self,
        config: FirecrackerConfig,
        session_directory: Path,
        *,
        startup_timeout_seconds: float = 5.0,
        doctor_fn: Callable[[FirecrackerConfig], MicrovmDoctorReport] = doctor,
        process_factory: Callable[..., FirecrackerProcess] = subprocess.Popen,
        api_client_factory: Callable[[Path], FirecrackerApiClient] = FirecrackerApiClient,
        socket_ready: Callable[[Path], bool] | None = None,
    ) -> None:
        if config.vcpu_count <= 0:
            raise ValueError("vcpu_count must be positive")
        if config.memory_mib <= 0:
            raise ValueError("memory_mib must be positive")
        if startup_timeout_seconds <= 0:
            raise ValueError("startup_timeout_seconds must be positive")

        self.config = config
        self.session_directory = session_directory.expanduser().resolve()
        self.startup_timeout_seconds = startup_timeout_seconds
        self._doctor = doctor_fn
        self._process_factory = process_factory
        self._api_client_factory = api_client_factory
        self._socket_ready = socket_ready or Path.exists
        self._process: FirecrackerProcess | None = None

    def start(
        self,
        *,
        evidence: EvidenceWriter | None = None,
    ) -> FirecrackerLaunchResult:
        report = self._doctor(self.config)
        if not report.available:
            if evidence is not None:
                evidence.record_event(
                    "microvm_blocked",
                    {"issues": report.issues},
                )
            return FirecrackerLaunchResult(
                started=False,
                issues=report.issues,
            )

        self.session_directory.mkdir(parents=True, exist_ok=True)
        socket_path = self.session_directory / "firecracker.sock"
        if socket_path.exists():
            socket_path.unlink()

        if evidence is not None:
            evidence.record_event(
                "microvm_starting",
                {"socket_path": socket_path},
            )

        self._process = self._process_factory(
            [self.config.binary, "--api-sock", socket_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        try:
            self._wait_for_socket(socket_path)
            client = self._api_client_factory(socket_path)
            client.put(
                "/machine-config",
                {
                    "vcpu_count": self.config.vcpu_count,
                    "mem_size_mib": self.config.memory_mib,
                    "smt": False,
                },
            )
            client.put(
                "/boot-source",
                {
                    "kernel_image_path": str(self.config.kernel),
                    "boot_args": "console=ttyS0 reboot=k panic=1 pci=off",
                },
            )
            client.put(
                "/drives/rootfs",
                {
                    "drive_id": "rootfs",
                    "path_on_host": str(self.config.rootfs),
                    "is_root_device": True,
                    "is_read_only": False,
                },
            )
            client.put("/actions", {"action_type": "InstanceStart"})
        except Exception as error:
            self.stop()
            if evidence is not None:
                evidence.record_event(
                    "microvm_failed",
                    {"error": type(error).__name__, "message": str(error)},
                )
            raise

        if evidence is not None:
            evidence.record_event(
                "microvm_started",
                {"socket_path": socket_path},
            )
        return FirecrackerLaunchResult(True, socket_path=socket_path)

    def stop(self) -> None:
        if self._process is None or self._process.poll() is not None:
            return
        self._process.terminate()
        self._process.wait(timeout=5.0)

    def _wait_for_socket(self, socket_path: Path) -> None:
        deadline = time.monotonic() + self.startup_timeout_seconds
        while time.monotonic() < deadline:
            if self._socket_ready(socket_path):
                return
            if self._process is not None and self._process.poll() is not None:
                raise FirecrackerLaunchError("Firecracker exited before its API socket was ready")
            time.sleep(0.05)
        raise FirecrackerLaunchError("Timed out waiting for Firecracker API socket")
