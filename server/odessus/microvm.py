from __future__ import annotations

import os
import platform
from dataclasses import dataclass
from pathlib import Path

@dataclass(frozen=True, slots=True)
class FirecrackerConfig:
    binary: Path
    kernel: Path
    rootfs: Path
    vcpu_count: int = 1
    memory_mib: int = 256


@dataclass(frozen=True, slots=True)
class MicrovmDoctorReport:
    available: bool
    issues: tuple[str, ...]

def doctor_host(
    *,
    system_name: str | None = None,
    kvm_path: Path = Path("/dev/kvm"),
) -> MicrovmDoctorReport:
    """Answer "can this machine ever host Firecracker?" without asset paths."""
    issues: list[str] = []

    if (system_name or platform.system()) != "Linux":
        issues.append("Firecracker requires a Linux host")

    if not kvm_path.exists():
        issues.append("/dev/kvm is unavailable")
    elif not os.access(kvm_path, os.R_OK | os.W_OK):
        issues.append("/dev/kvm is not readable and writable")

    return MicrovmDoctorReport(
        available=not issues,
        issues=tuple(issues),
    )


def doctor(
    config: FirecrackerConfig,
    *,
    system_name: str | None = None,
    kvm_path: Path = Path("/dev/kvm"),
) -> MicrovmDoctorReport:
    report = doctor_host(system_name=system_name, kvm_path=kvm_path)
    issues = list(report.issues)

    if not config.binary.is_file():
        issues.append("Firecracker binary is missing")

    if not config.kernel.is_file():
        issues.append("Firecracker kernel image is missing")

    if not config.rootfs.is_file():
        issues.append("Firecracker rootfs image is missing")

    return MicrovmDoctorReport(
        available=not issues,
        issues=tuple(issues),
    )