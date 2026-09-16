from __future__ import annotations

import os
import platform
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping


VIRTUALIZATION_FRAMEWORK = Path(
    "/System/Library/Frameworks/Virtualization.framework"
)
VIRTUALIZATION_ENTITLEMENT = "com.apple.security.virtualization"
APPLE_VIRTUALIZATION_ENV = {
    "executor": "ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR",
    "kernel": "ODESSUS_APPLE_VIRTUALIZATION_KERNEL",
    "rootfs": "ODESSUS_APPLE_VIRTUALIZATION_ROOTFS",
}


@dataclass(frozen=True, slots=True)
class AppleVirtualizationConfig:
    executor: Path
    kernel: Path
    rootfs: Path
    vcpu_count: int = 2
    memory_mib: int = 512
    vsock_port: int = 1024

    def validate(self) -> None:
        for name, path in (
            ("executor", self.executor),
            ("kernel", self.kernel),
            ("rootfs", self.rootfs),
        ):
            if not path.is_absolute():
                raise ValueError(f"{name} must be absolute")
        if self.vcpu_count <= 0 or self.memory_mib <= 0:
            raise ValueError("Apple VM resources must be positive")
        if not 1 <= self.vsock_port <= 65535:
            raise ValueError("vsock_port must be between 1 and 65535")


def load_apple_virtualization_config(
    env: Mapping[str, str] | None = None,
) -> tuple[AppleVirtualizationConfig | None, tuple[str, ...]]:
    values = env if env is not None else os.environ
    issues: list[str] = []
    paths: dict[str, Path] = {}

    for name, variable in APPLE_VIRTUALIZATION_ENV.items():
        value = values.get(variable, "").strip()
        if not value:
            issues.append(f"Apple Virtualization {name} is not configured")
            continue
        path = Path(value).expanduser()
        if not path.is_absolute():
            issues.append(f"Apple Virtualization {name} must be absolute")
        paths[name] = path

    def integer(name: str, variable: str, default: int) -> int:
        value = values.get(variable)
        if value is None or not value.strip():
            return default
        try:
            return int(value)
        except ValueError:
            issues.append(f"Apple Virtualization {name} must be an integer")
            return default

    vcpu_count = integer(
        "vcpus",
        "ODESSUS_APPLE_VIRTUALIZATION_VCPUS",
        2,
    )
    memory_mib = integer(
        "memory_mib",
        "ODESSUS_APPLE_VIRTUALIZATION_MEMORY_MIB",
        512,
    )
    vsock_port = integer(
        "vsock_port",
        "ODESSUS_APPLE_VIRTUALIZATION_VSOCK_PORT",
        1024,
    )
    if vcpu_count <= 0 or memory_mib <= 0:
        issues.append("Apple VM resources must be positive")
    if not 1 <= vsock_port <= 65535:
        issues.append("vsock_port must be between 1 and 65535")

    config: AppleVirtualizationConfig | None = None
    if len(paths) == len(APPLE_VIRTUALIZATION_ENV) and not issues:
        config = AppleVirtualizationConfig(
            executor=paths["executor"],
            kernel=paths["kernel"],
            rootfs=paths["rootfs"],
            vcpu_count=vcpu_count,
            memory_mib=memory_mib,
            vsock_port=vsock_port,
        )
        config.validate()

    return (config, ()) if config is not None else (None, tuple(issues))


@dataclass(frozen=True, slots=True)
class AppleVirtualizationReport:
    host_capable: bool
    executor_available: bool
    architecture: str
    issues: tuple[str, ...] = ()


def _readable(path: Path) -> bool:
    return os.access(path, os.R_OK)


def _has_virtualization_entitlement(executable: Path) -> bool:
    try:
        result = subprocess.run(
            ["codesign", "-d", "--entitlements", "-", str(executable)],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    output = (result.stdout or "") + (result.stderr or "")
    return VIRTUALIZATION_ENTITLEMENT in output


def apple_virtualization_doctor(
    *,
    system: str | None = None,
    machine: str | None = None,
    framework_exists: Callable[[Path], bool] = Path.exists,
    executor: Path | None = None,
    kernel: Path | None = None,
    rootfs: Path | None = None,
    config: AppleVirtualizationConfig | None = None,
    config_issues: tuple[str, ...] = (),
    entitlement_exists: Callable[[Path], bool] = _has_virtualization_entitlement,
    asset_exists: Callable[[Path], bool] = Path.is_file,
    asset_readable: Callable[[Path], bool] = _readable,
) -> AppleVirtualizationReport:
    """Report host capability separately from an installed VM executor."""
    host_system = system or platform.system()
    architecture = machine or platform.machine()
    issues: list[str] = []

    if host_system != "Darwin":
        issues.append("Apple Virtualization.framework requires macOS")
    if architecture != "arm64":
        issues.append(
            "Apple Virtualization.framework target requires Apple Silicon arm64"
        )
    if not framework_exists(VIRTUALIZATION_FRAMEWORK):
        issues.append("Apple Virtualization.framework is unavailable")

    if config is not None:
        try:
            config.validate()
        except ValueError as error:
            config_issues = (*config_issues, str(error))
        executor = config.executor
        kernel = config.kernel
        rootfs = config.rootfs

    readiness_issues = list(config_issues)
    if executor is None:
        if not config_issues:
            readiness_issues.append(
                "Apple Virtualization.framework executor is not installed"
            )
        executor_path_ready = False
    else:
        executor_path_ready = (
            executor.is_absolute()
            and asset_exists(executor)
            and asset_readable(executor)
            and os.access(executor, os.X_OK)
        )
        if not executor.is_absolute():
            readiness_issues.append(
                "Apple Virtualization executor path must be absolute"
            )
        elif not asset_exists(executor):
            readiness_issues.append(
                "Apple Virtualization executor is missing"
            )
        elif not asset_readable(executor):
            readiness_issues.append(
                "Apple Virtualization executor is not readable"
            )
        elif not os.access(executor, os.X_OK):
            readiness_issues.append(
                "Apple Virtualization executor is not executable"
            )

        for name, path in (("kernel", kernel), ("rootfs", rootfs)):
            if path is None:
                readiness_issues.append(
                    f"Apple Virtualization {name} is not configured"
                )
            elif not path.is_absolute():
                readiness_issues.append(
                    f"Apple Virtualization {name} path must be absolute"
                )
            elif not asset_exists(path):
                readiness_issues.append(
                    f"Apple Virtualization {name} is missing"
                )
            elif not asset_readable(path):
                readiness_issues.append(
                    f"Apple Virtualization {name} is not readable"
                )

    host_capable = not issues
    if host_capable and executor_path_ready:
        try:
            entitled = entitlement_exists(executor)
        except Exception:
            entitled = False
        if not entitled:
            readiness_issues.append(
                "Apple Virtualization executor lacks "
                f"{VIRTUALIZATION_ENTITLEMENT} entitlement"
            )

    executor_available = host_capable and not readiness_issues
    return AppleVirtualizationReport(
        host_capable=host_capable,
        executor_available=executor_available,
        architecture=architecture,
        issues=tuple([*issues, *readiness_issues]),
    )
