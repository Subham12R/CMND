"""`odessus doctor`: one readiness report for everything the MVP touches.

Each check says what it found and, when something is missing, the one command
that fixes it. Required checks gate the exit code; optional ones only inform.
Nothing is installed or started.
"""

from __future__ import annotations

import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PROXY_BINARY = REPO_ROOT / "dist" / "odessus-egress-proxy"


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: str  # "ok" | "warn" | "fail"
    detail: str
    fix: str | None = None
    required: bool = False

    def document(self) -> dict[str, object]:
        return {
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "fix": self.fix,
            "required": self.required,
        }


def _python() -> Check:
    version = sys.version_info
    ok = version >= (3, 12)
    return Check(
        "Python",
        "ok" if ok else "fail",
        f"{version.major}.{version.minor}.{version.micro}",
        None if ok else "uv python install 3.13",
        required=True,
    )


def _control_store() -> Check:
    from odessus.stdio import default_store

    try:
        health = default_store().health()
    except Exception as error:  # a doctor must report, not crash
        return Check("Control store (PostgreSQL)", "fail", type(error).__name__,
                     "brew services start postgresql@17", required=True)
    if health.available:
        return Check("Control store (PostgreSQL)", "ok",
                     f"database {health.database}, pgvector {health.vector_version}", required=True)
    return Check("Control store (PostgreSQL)", "fail", health.reason or "unavailable",
                 "brew services start postgresql@17", required=True)


def _docker() -> Check:
    from odessus.docker_executor import docker_doctor

    report = docker_doctor()
    if report.available:
        kind = report.kind.value if report.kind is not None else "docker"
        return Check("Container runtime", "ok", kind)
    return Check("Container runtime", "warn", "; ".join(report.issues) or "no Docker-compatible daemon",
                 "open -a OrbStack")


def _egress_proxy() -> Check:
    if DEFAULT_PROXY_BINARY.is_file():
        return Check("Egress proxy binary", "ok", str(DEFAULT_PROXY_BINARY))
    return Check("Egress proxy binary", "warn", "not built (needed for allowlisted network)",
                 "scripts/build-docker-egress-proxy.sh")


def _agents() -> Check:
    from odessus.profiles import ProfileService

    found = [item.name for item in ProfileService().discover()]
    if not found:
        return Check("Agent CLIs", "warn", "none found on PATH",
                     "install claude, codex, gemini, opencode, pi or agy")
    return Check("Agent CLIs", "ok", ", ".join(sorted(set(found))))


def _secrets() -> Check:
    from odessus.secrets import default_secrets_path

    path = default_secrets_path()
    if not path.exists():
        return Check("Secrets file", "warn", f"{path} does not exist (only needed for secret injection)",
                     f"install -m 600 /dev/null {path}")
    mode = path.stat().st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        return Check("Secrets file", "fail", f"{path} is readable by group/others", f"chmod 600 {path}",
                     required=True)
    names = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#") and "=" in line:
            names += 1
    return Check("Secrets file", "ok", f"{path} (private, {names} entr{'y' if names == 1 else 'ies'})")


def _tool(name: str, label: str, fix: str) -> Callable[[], Check]:
    def check() -> Check:
        path = shutil.which(name)
        if path:
            return Check(label, "ok", path)
        return Check(label, "warn", "not installed", fix)
    return check


CHECKS: tuple[Callable[[], Check], ...] = (
    _python,
    _control_store,
    _agents,
    _secrets,
    _docker,
    _egress_proxy,
    _tool("bun", "Bun (terminal UI)", "curl -fsSL https://bun.sh/install | bash"),
    _tool("swift", "Swift (macOS app)", "xcode-select --install"),
    _tool("go", "Go (builds the egress proxy)", "brew install go"),
)


def run_checks(checks: tuple[Callable[[], Check], ...] = CHECKS) -> list[Check]:
    results = []
    for check in checks:
        try:
            results.append(check())
        except Exception as error:
            results.append(Check(getattr(check, "__name__", "check").strip("_"), "fail", type(error).__name__))
    return results


def ready(results: list[Check]) -> bool:
    return all(result.status != "fail" for result in results if result.required)
