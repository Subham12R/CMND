from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from enum import StrEnum
from typing import Callable


class ContainerRuntimeKind(StrEnum):
    ORBSTACK = "orbstack"
    DOCKER_DESKTOP = "docker_desktop"
    DOCKER_COMPATIBLE = "docker_compatible"


@dataclass(frozen=True, slots=True)
class ContainerRuntimeReport:
    available: bool
    kind: ContainerRuntimeKind | None = None
    docker_prefix: tuple[str, ...] = ()
    server_version: str | None = None
    issues: tuple[str, ...] = ()


CommandRunner = Callable[..., subprocess.CompletedProcess[str]]


def _run(argv, timeout):
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def resolve_container_runtime(
    *,
    runner: CommandRunner = _run,
    which: Callable[[str], str | None] = shutil.which,
) -> ContainerRuntimeReport:
    """Resolve a Docker-compatible runtime without mutating global context.

    A running OrbStack instance is addressed explicitly and wins over the
    caller's active Docker context. Other Docker-compatible daemons remain a
    deterministic fallback.
    """
    if which("docker") is None:
        return ContainerRuntimeReport(
            available=False,
            issues=("Docker CLI is not installed or not runnable",),
        )

    if which("orbctl") is not None:
        try:
            status = runner(["orbctl", "status"], 3.0)
        except (OSError, subprocess.SubprocessError):
            status = None
        if status is not None and status.returncode == 0:
            status_text = (status.stdout or "").strip().lower()
            if "running" in status_text:
                prefix = ("docker", "--context", "orbstack")
                probe = _probe(prefix, runner)
                if probe is not None:
                    return ContainerRuntimeReport(
                        available=True,
                        kind=ContainerRuntimeKind.ORBSTACK,
                        docker_prefix=prefix,
                        server_version=probe,
                    )

    try:
        context_result = runner(["docker", "context", "show"], 3.0)
        context = (
            (context_result.stdout or "").strip()
            if context_result.returncode == 0
            else ""
        )
        version = _probe(("docker",), runner)
    except (OSError, subprocess.SubprocessError):
        version = None
        context = ""

    if version is None:
        return ContainerRuntimeReport(
            available=False,
            issues=("no reachable Docker-compatible daemon",),
        )

    if context == "orbstack":
        kind = ContainerRuntimeKind.ORBSTACK
    elif context.startswith("desktop"):
        kind = ContainerRuntimeKind.DOCKER_DESKTOP
    else:
        kind = ContainerRuntimeKind.DOCKER_COMPATIBLE
    return ContainerRuntimeReport(
        available=True,
        kind=kind,
        docker_prefix=("docker",),
        server_version=version,
    )


def _probe(prefix: tuple[str, ...], runner: CommandRunner) -> str | None:
    try:
        result = runner(
            [*prefix, "info", "--format", "{{.ServerVersion}}"],
            5.0,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    version = (result.stdout or "").strip()
    return version or None
