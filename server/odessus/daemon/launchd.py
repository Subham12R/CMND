"""Run odessusd as a per-user LaunchAgent.

``install`` writes ``~/Library/LaunchAgents/dev.odessus.daemon.plist`` and
bootstraps it into the user's GUI domain, so the daemon starts at login,
runs in the user's session (where the login Keychain and the agents'
sign-ins are reachable), and is restarted if it crashes but not after a
clean stop. ``uninstall`` boots it out and removes the plist; the state
directory is left alone.

The plist holds no secrets. Its environment is only ``PATH`` and ``LANG``
as captured at install time, because launchd's default ``PATH`` lacks
Homebrew and the agents need their toolchains.
"""

from __future__ import annotations

import os
import plistlib
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping


LABEL = "dev.odessus.daemon"
LAUNCHCTL = "/bin/launchctl"
LAUNCHCTL_ENV = "ODESSUS_LAUNCHCTL"  # test hook: a stand-in launchctl
AGENTS_DIR_ENV = "ODESSUS_LAUNCH_AGENTS_DIR"  # test hook: where the plist goes
CAPTURED_ENV = ("PATH", "LANG")
LOG_NAME = "odessusd.log"
_BOOTSTRAP_BUSY = 5  # launchctl's EIO: the previous instance is still being torn down
_FIELD = re.compile(r"^\t(state|pid|last exit code|last terminating signal) = (.+)$", re.MULTILINE)


class LaunchdError(RuntimeError):
    pass


def default_agents_dir() -> Path:
    override = os.environ.get(AGENTS_DIR_ENV)
    return Path(override).expanduser() if override else Path.home() / "Library" / "LaunchAgents"


def launch_agent_plist(
    *,
    state_dir: Path,
    socket_path: Path | None = None,
    secret_store: str | None = None,
    python: str = sys.executable,
    environ: Mapping[str, str] | None = None,
    label: str = LABEL,
) -> dict[str, object]:
    state_dir = state_dir.expanduser().resolve()
    environ = os.environ if environ is None else environ
    arguments = [python, "-m", "odessus", "daemon", "serve", "--state-dir", str(state_dir)]
    if socket_path is not None:
        arguments += ["--socket", str(socket_path.expanduser().resolve())]
    if secret_store is not None:
        arguments += ["--secret-store", secret_store]
    log = str(state_dir / "logs" / LOG_NAME)
    return {
        "Label": label,
        "ProgramArguments": arguments,
        "WorkingDirectory": str(state_dir),
        "EnvironmentVariables": {key: environ[key] for key in CAPTURED_ENV if environ.get(key)},
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},  # restart after a crash, not after a clean stop
        "ThrottleInterval": 10,
        "ProcessType": "Standard",  # agent turns are children; Background would throttle them
        "Umask": 0o077,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


@dataclass(frozen=True, slots=True)
class LaunchAgentStatus:
    installed: bool
    loaded: bool
    state: str | None
    pid: int | None
    last_exit_code: str | None
    last_signal: str | None  # launchd prints this instead of an exit code after a signal death
    plist: str

    def as_dict(self) -> dict[str, object]:
        return {
            "installed": self.installed,
            "loaded": self.loaded,
            "state": self.state,
            "pid": self.pid,
            "last_exit_code": self.last_exit_code,
            "last_signal": self.last_signal,
            "plist": self.plist,
        }


Runner = Callable[..., subprocess.CompletedProcess]


class LaunchAgentManager:
    def __init__(
        self,
        *,
        label: str = LABEL,
        agents_dir: Path | None = None,
        uid: int | None = None,
        launchctl: str | None = None,
        runner: Runner = subprocess.run,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.label = label
        self.plist_path = (agents_dir or default_agents_dir()) / f"{label}.plist"
        self.domain = f"gui/{os.getuid() if uid is None else uid}"
        self.service = f"{self.domain}/{label}"
        self._launchctl = launchctl or os.environ.get(LAUNCHCTL_ENV) or LAUNCHCTL
        self._run = runner
        self._sleep = sleep

    def install(self, plist: Mapping[str, object]) -> LaunchAgentStatus:
        if plist.get("Label") != self.label:
            raise LaunchdError("plist label does not match this LaunchAgent")
        state_dir = Path(str(plist["WorkingDirectory"]))
        state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        (state_dir / "logs").mkdir(exist_ok=True, mode=0o700)  # launchd won't create it
        self._write_plist(plist)
        if self.status().loaded:
            self._bootout()  # reinstall picks up the new plist
        for attempt in range(5):
            completed = self._launchctl_call("bootstrap", self.domain, str(self.plist_path))
            if completed.returncode == 0:
                return self.status()
            if completed.returncode != _BOOTSTRAP_BUSY:
                break
            self._sleep(0.2 * (attempt + 1))
        raise LaunchdError(f"launchctl bootstrap failed: {_detail(completed)}")

    def uninstall(self) -> dict[str, bool]:
        was_loaded = self.status().loaded
        if was_loaded:
            self._bootout()
        try:
            self.plist_path.unlink()
            removed = True
        except FileNotFoundError:
            removed = False
        return {"was_loaded": was_loaded, "removed_plist": removed}

    def status(self) -> LaunchAgentStatus:
        completed = self._launchctl_call("print", self.service)
        fields = dict(_FIELD.findall(completed.stdout or "")) if completed.returncode == 0 else {}
        pid = fields.get("pid")
        return LaunchAgentStatus(
            installed=self.plist_path.is_file(),
            loaded=completed.returncode == 0,
            state=fields.get("state"),
            pid=int(pid) if pid and pid.isdigit() else None,
            last_exit_code=fields.get("last exit code"),
            last_signal=fields.get("last terminating signal"),
            plist=str(self.plist_path),
        )

    def _write_plist(self, plist: Mapping[str, object]) -> None:
        self.plist_path.parent.mkdir(parents=True, exist_ok=True)
        staging = self.plist_path.with_name(f".{self.plist_path.name}.tmp")
        with open(staging, "wb") as handle:
            plistlib.dump(dict(plist), handle)
        os.chmod(staging, 0o644)  # launchd refuses group- or world-writable plists
        os.replace(staging, self.plist_path)

    def _bootout(self) -> None:
        completed = self._launchctl_call("bootout", self.service)
        if completed.returncode != 0 and self.status().loaded:
            raise LaunchdError(f"launchctl bootout failed: {_detail(completed)}")

    def _launchctl_call(self, *arguments: str) -> subprocess.CompletedProcess:
        try:
            return self._run(
                [self._launchctl, *arguments], capture_output=True, text=True, timeout=30, check=False
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise LaunchdError(f"launchctl is unavailable: {error}") from error


def _detail(completed: subprocess.CompletedProcess) -> str:
    text = (completed.stderr or completed.stdout or "").strip()
    return text.splitlines()[-1] if text else f"exit {completed.returncode}"
