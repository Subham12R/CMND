from __future__ import annotations

import os
import platform
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from odessus.apple_virtualization import (
    APPLE_VIRTUALIZATION_ENV,
    AppleVirtualizationConfig,
    AppleVirtualizationReport,
    apple_virtualization_doctor,
    load_apple_virtualization_config,
)
from odessus.models import IsolationMode
from odessus.microvm import FirecrackerConfig


DEFAULT_KVM_PATH = Path("/dev/kvm")
FIRECRACKER_ENV = (
    "ODESSUS_FIRECRACKER_BIN",
    "ODESSUS_FIRECRACKER_KERNEL",
    "ODESSUS_FIRECRACKER_ROOTFS",
)


@dataclass(frozen=True, slots=True)
class HostBackendReport:
    """The best local backend candidate for the current host."""

    mode: IsolationMode | None
    host_system: str
    architecture: str
    ready: bool | None
    issues: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class WindowsCapabilityChecks:
    """Injected Windows facts; PowerShell collection belongs to Phase D."""

    edition: str | None = None
    hyperv_enabled: bool | None = None
    slat_supported: bool | None = None
    virtualization_firmware_enabled: bool | None = None
    wsl2_available: bool | None = None
    nested_virtualization: bool | None = None
    wsl2_kvm_available: bool | None = None


PathCheck = Callable[[Path], bool]


def _exists(path: Path) -> bool:
    return os.path.exists(path)


def _read_write(path: Path) -> bool:
    return os.access(path, os.R_OK | os.W_OK)


def host_backend(
    *,
    system: str | None = None,
    machine: str | None = None,
    kvm_path: Path = DEFAULT_KVM_PATH,
    firecracker_config: FirecrackerConfig | None = None,
    env: Mapping[str, str] | None = None,
    kvm_exists: PathCheck = _exists,
    kvm_accessible: PathCheck = _read_write,
    asset_exists: PathCheck = Path.is_file,
    framework_exists: PathCheck | None = None,
    entitlement_exists: PathCheck | None = None,
    executor: Path | None = None,
    apple_config: AppleVirtualizationConfig | None = None,
    apple_report: AppleVirtualizationReport | None = None,
    windows_checks: WindowsCapabilityChecks | None = None,
    windows_probe: Callable[[], WindowsCapabilityChecks] | None = None,
) -> HostBackendReport:
    """Probe local execution capability without network or provider calls.

    The path and Windows checks are injectable so unsupported hosts can be
    tested deterministically. Windows PowerShell probes are intentionally
    deferred until the Hyper-V executor milestone.
    """
    host_system = system or platform.system()
    architecture = machine or platform.machine()
    try:
        if host_system == "Linux":
            return _linux_report(
                host_system,
                architecture,
                kvm_path=kvm_path,
                firecracker_config=firecracker_config,
                env=env,
                kvm_exists=kvm_exists,
                kvm_accessible=kvm_accessible,
                asset_exists=asset_exists,
            )
        if host_system == "Darwin":
            return _darwin_report(
                host_system,
                architecture,
                framework_exists=framework_exists,
                entitlement_exists=entitlement_exists,
                executor=executor,
                apple_config=apple_config,
                env=env,
                asset_exists=asset_exists,
                apple_report=apple_report,
            )
        if host_system == "Windows":
            checks = windows_checks
            if checks is None and windows_probe is not None:
                checks = windows_probe()
            return _windows_report(host_system, architecture, checks)
        return HostBackendReport(
            mode=None,
            host_system=host_system,
            architecture=architecture,
            ready=None,
            issues=(f"unsupported host system: {host_system}",),
        )
    except Exception as error:  # a doctor must report degraded state, not crash
        return HostBackendReport(
            mode=_candidate_for(host_system),
            host_system=host_system,
            architecture=architecture,
            ready=False if host_system in {"Linux", "Darwin", "Windows"} else None,
            issues=(f"host capability probe failed: {type(error).__name__}",),
        )


def _linux_report(
    host_system: str,
    architecture: str,
    *,
    kvm_path: Path,
    firecracker_config: FirecrackerConfig | None,
    env: Mapping[str, str] | None,
    kvm_exists: PathCheck,
    kvm_accessible: PathCheck,
    asset_exists: PathCheck,
) -> HostBackendReport:
    issues: list[str] = []
    if architecture.lower() not in {"x86_64", "amd64", "aarch64", "arm64"}:
        issues.append("Firecracker requires x86_64 or aarch64 Linux")

    if not kvm_exists(kvm_path):
        issues.append("/dev/kvm is unavailable")
    elif not kvm_accessible(kvm_path):
        issues.append("/dev/kvm is not readable and writable")

    config = firecracker_config or _config_from_env(
        env if env is not None else os.environ
    )
    if config is None:
        issues.extend(
            f"Firecracker {name} asset is not configured"
            for name in ("binary", "kernel", "rootfs")
        )
    else:
        for name, path in (
            ("binary", config.binary),
            ("kernel", config.kernel),
            ("rootfs", config.rootfs),
        ):
            if not asset_exists(path):
                issues.append(f"Firecracker {name} is missing")

    return HostBackendReport(
        mode=IsolationMode.FIRECRACKER,
        host_system=host_system,
        architecture=architecture,
        ready=not issues,
        issues=tuple(issues),
    )


def _darwin_report(
    host_system: str,
    architecture: str,
    *,
    framework_exists: PathCheck | None,
    entitlement_exists: PathCheck | None,
    executor: Path | None,
    apple_config: AppleVirtualizationConfig | None,
    env: Mapping[str, str] | None,
    asset_exists: PathCheck,
    apple_report: AppleVirtualizationReport | None,
) -> HostBackendReport:
    if apple_report is None:
        config_issues: tuple[str, ...] = ()
        if apple_config is None and executor is None:
            values = env if env is not None else os.environ
            if any(variable in values for variable in APPLE_VIRTUALIZATION_ENV.values()):
                apple_config, config_issues = load_apple_virtualization_config(values)

        kwargs: dict[str, object] = {
            "system": host_system,
            "machine": architecture,
            "executor": executor,
            "config": apple_config,
            "config_issues": config_issues,
            "asset_exists": asset_exists,
        }
        if framework_exists is not None:
            kwargs["framework_exists"] = framework_exists
        if entitlement_exists is not None:
            kwargs["entitlement_exists"] = entitlement_exists
        apple_report = apple_virtualization_doctor(**kwargs)

    return HostBackendReport(
        mode=IsolationMode.APPLE_VIRTUALIZATION,
        host_system=host_system,
        architecture=architecture,
        ready=apple_report.executor_available,
        issues=apple_report.issues,
    )


def _windows_report(
    host_system: str,
    architecture: str,
    checks: WindowsCapabilityChecks | None,
) -> HostBackendReport:
    if checks is None:
        return HostBackendReport(
            mode=IsolationMode.HYPERV,
            host_system=host_system,
            architecture=architecture,
            ready=False,
            issues=("Windows Hyper-V capability probes are deferred to Phase D",),
        )

    hyperv_issues = _hyperv_issues(checks)
    if not hyperv_issues:
        return HostBackendReport(
            mode=IsolationMode.HYPERV,
            host_system=host_system,
            architecture=architecture,
            ready=True,
        )

    wsl2_issues = _wsl2_issues(checks)
    if not wsl2_issues:
        return HostBackendReport(
            mode=IsolationMode.WSL2,
            host_system=host_system,
            architecture=architecture,
            ready=True,
            issues=(
                "Hyper-V is unavailable; using verified WSL2 KVM fallback",
            ),
        )

    return HostBackendReport(
        mode=IsolationMode.HYPERV,
        host_system=host_system,
        architecture=architecture,
        ready=False,
        issues=tuple(hyperv_issues + wsl2_issues),
    )


def _hyperv_issues(checks: WindowsCapabilityChecks) -> list[str]:
    issues: list[str] = []
    edition = (checks.edition or "").strip().lower()
    edition_tokens = set(edition.replace("-", " ").split())
    if not edition:
        issues.append("Windows edition could not be verified")
    elif not edition_tokens.intersection({"pro", "professional", "enterprise"}):
        issues.append("Hyper-V requires Windows Pro or Enterprise")

    for value, enabled, unavailable in (
        (
            checks.hyperv_enabled,
            "Hyper-V optional feature is disabled",
            "Hyper-V optional feature state could not be verified",
        ),
        (
            checks.slat_supported,
            "SLAT is unavailable",
            "SLAT support could not be verified",
        ),
        (
            checks.virtualization_firmware_enabled,
            "virtualization firmware is disabled",
            "virtualization firmware state could not be verified",
        ),
    ):
        if value is False:
            issues.append(enabled)
        elif value is not True:
            issues.append(unavailable)
    return issues


def _wsl2_issues(checks: WindowsCapabilityChecks) -> list[str]:
    issues: list[str] = []
    for value, unavailable, disabled in (
        (
            checks.wsl2_available,
            "WSL2 availability could not be verified",
            "WSL2 is unavailable",
        ),
        (
            checks.nested_virtualization,
            "WSL2 nested virtualization state could not be verified",
            "WSL2 nested virtualization is disabled",
        ),
        (
            checks.wsl2_kvm_available,
            "/dev/kvm availability inside WSL2 could not be verified",
            "/dev/kvm is unavailable inside WSL2",
        ),
    ):
        if value is False:
            issues.append(disabled)
        elif value is not True:
            issues.append(unavailable)
    return issues


def _config_from_env(env: Mapping[str, str]) -> FirecrackerConfig | None:
    values = tuple(env.get(name) for name in FIRECRACKER_ENV)
    if not all(values):
        return None
    return FirecrackerConfig(*(Path(value) for value in values if value))


def _candidate_for(system: str) -> IsolationMode | None:
    return {
        "Linux": IsolationMode.FIRECRACKER,
        "Darwin": IsolationMode.APPLE_VIRTUALIZATION,
        "Windows": IsolationMode.HYPERV,
    }.get(system)
