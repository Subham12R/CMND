from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from typing import Callable

from odessus.container_runtime import (
    ContainerRuntimeReport,
    resolve_container_runtime,
)
from odessus.host_capabilities import HostBackendReport, host_backend


START_TIMEOUT_SECONDS = 15.0
CommandRunner = Callable[..., subprocess.CompletedProcess[str]]
RuntimeProbe = Callable[..., ContainerRuntimeReport]
HostProbe = Callable[[], HostBackendReport]


@dataclass(frozen=True, slots=True)
class LocalBackendStartupReport:
    """Readiness and bounded startup results for local execution backends."""

    container_runtime: ContainerRuntimeReport
    host_backend: HostBackendReport
    orbstack_started: bool = False
    issues: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        return self.container_runtime.available or self.host_backend.ready is True

    def document(self) -> dict[str, object]:
        runtime = self.container_runtime.kind
        return {
            "ready": self.ready,
            "orbstack_started": self.orbstack_started,
            "issues": list(self.issues),
            "container_runtime": {
                "available": self.container_runtime.available,
                "runtime": runtime.value if runtime is not None else None,
                "server_version": self.container_runtime.server_version,
                "issues": list(self.container_runtime.issues),
            },
            "host_backend": {
                "mode": (
                    self.host_backend.mode.value
                    if self.host_backend.mode is not None
                    else None
                ),
                "host_system": self.host_backend.host_system,
                "architecture": self.host_backend.architecture,
                "ready": self.host_backend.ready,
                "issues": list(self.host_backend.issues),
            },
        }


def _run(argv, timeout):
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _orbstack_running(
    runner: CommandRunner,
) -> bool | None:
    try:
        result = runner(["orbctl", "status"], 3.0)
    except (OSError, subprocess.SubprocessError):
        return None
    text = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
    if "running" in text and result.returncode == 0:
        return True
    if "stopped" in text:
        return False
    return None


def prepare_local_backends(
    *,
    auto_start: bool = False,
    runner: CommandRunner | None = None,
    which: Callable[[str], str | None] = shutil.which,
    runtime_probe: RuntimeProbe = resolve_container_runtime,
    host_probe: HostProbe = host_backend,
) -> LocalBackendStartupReport:
    """Probe local runtimes and optionally start an already-installed OrbStack.

    No cloud or network service is contacted. Virtualization.framework is only
    probed; its executor owns VM startup once one is installed.
    """
    run = runner or _run
    container = runtime_probe(runner=run, which=which)
    issues = list(container.issues)
    started = False

    if auto_start and which("docker") and which("orbctl"):
        orb_running = _orbstack_running(run)
        if orb_running is False:
            try:
                result = run(["orbctl", "start"], START_TIMEOUT_SECONDS)
            except (OSError, subprocess.SubprocessError) as error:
                result = None
                issues.append(
                    f"OrbStack auto-start failed: {type(error).__name__}"
                )
            if result is not None:
                if result.returncode == 0:
                    started = True
                    container = runtime_probe(runner=run, which=which)
                    issues = list(container.issues)
                else:
                    detail = (result.stderr or "").strip().splitlines()
                    suffix = f": {detail[0][:200]}" if detail else ""
                    issues.append(f"OrbStack auto-start failed{suffix}")
        elif orb_running is None:
            issues.append("OrbStack auto-start skipped: status is unknown")

    return LocalBackendStartupReport(
        container_runtime=container,
        host_backend=host_probe(),
        orbstack_started=started,
        issues=tuple(issues),
    )
