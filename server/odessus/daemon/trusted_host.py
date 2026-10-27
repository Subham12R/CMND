"""The ``trusted_host`` execution target: today's headless launch, expressed as a Run.

A trusted_host turn runs the user's own signed-in agent CLI with no sandbox,
so it only starts after the operator grants that run's approval
(``approval.decide``). Guardrails kept from the trusted-host MVP:

- the agent works in a copy of the project (or, from Phase 2, the plan
  worktree), never the user's checkout;
- the environment is an allowlist, so no secrets are inherited;
- the prompt goes over stdin for every CLI that reads it there (Claude,
  Codex, agy). The others take it in argv, and ``process.prompt_transport``
  records which happened;
- high-sensitivity steps never get here; the domain blocks them.

Output is appended to ``runs/<run_id>/stdout.log`` and ``stderr.log`` as it
arrives and reported as ``run.output`` events (see ``evidence``).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from odessus.daemon.domain import ProjectionReader
from odessus.daemon.effects import RunnerUnavailable, TurnOutcome
from odessus.daemon.environment import agent_environment
from odessus.daemon.evidence import OutputReport, RunEvidence
from odessus.daemon.recovery import SystemProcessInspector
from odessus.host_process import HostProcessSupervisor, RunningHostProcess
from odessus.profiles import AGENT_LAUNCH_ARGV_TEMPLATES


DEFAULT_TURN_TIMEOUT_SECONDS = 1800.0
ARGV_PROMPT_DRIVERS = frozenset({"gemini", "pi", "opencode"})
PLACEHOLDER = re.compile(r"{(prompt|workspace)}")


@dataclass(frozen=True, slots=True)
class Launch:
    argv: tuple[str, ...]
    stdin: bytes | None
    prompt_transport: str  # stdin | argv


def build_launch(profile: Mapping[str, object], prompt: str, workspace: Path) -> Launch:
    driver = str(profile["driver"])
    executable = str(profile["executable"])
    if driver == "claude":
        # `--print` with no prompt argument reads the prompt from stdin.
        return Launch((executable, "--print"), prompt.encode(), "stdin")
    if driver == "codex":
        return Launch((executable, "exec", "-"), prompt.encode(), "stdin")
    if driver == "agy":
        # Verified on agy 1.4.0: stream-json input needs an explicit empty --print=.
        line = json.dumps({"event": "user", "message": {"role": "user", "content": prompt}}) + "\n"
        argv = (executable, "--input-format", "stream-json", "--output-format", "stream-json", "--print=")
        return Launch(argv, line.encode(), "stdin")
    if driver in ARGV_PROMPT_DRIVERS:
        template = AGENT_LAUNCH_ARGV_TEMPLATES[driver]
    elif driver == "custom" and profile.get("launch_args"):
        template = tuple(profile["launch_args"])  # type: ignore[arg-type]
    else:
        raise RunnerUnavailable(f"no trusted_host launch recipe for {driver} yet")
    values = {"prompt": prompt, "workspace": str(workspace)}
    argv = tuple(PLACEHOLDER.sub(lambda match: values[match[1]], argument) for argument in template)
    return Launch((executable, *argv), None, "argv")


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


class TrustedHostTurn:
    isolation_mode = "trusted_host"

    def __init__(
        self, running: RunningHostProcess, process: Mapping[str, object], evidence: RunEvidence, timeout: float
    ) -> None:
        self._running = running
        self.process = dict(process)
        self._evidence = evidence
        self._timeout = timeout
        self._interrupted = False

    def wait(self) -> TurnOutcome:
        try:
            result = self._running.wait(timeout_seconds=self._timeout)
        finally:
            self._evidence.close()  # the last output is reported before run.finished
        if result.status == "completed":
            return TurnOutcome("completed", exit_code=0)
        if result.status == "cancelled":
            return TurnOutcome("interrupted", reason="interrupted" if self._interrupted else result.reason)
        return TurnOutcome("failed", exit_code=result.exit_code, reason=result.reason)

    def interrupt(self) -> None:
        self._interrupted = True
        self._running.cancel()


class TrustedHostRunner:
    def __init__(
        self,
        reader: ProjectionReader,
        *,
        workspaces_root: Path,
        runs_root: Path,
        supervisor: HostProcessSupervisor | None = None,
        timeout_seconds: float = DEFAULT_TURN_TIMEOUT_SECONDS,
        environ: Mapping[str, str] | None = None,
        start_time: Callable[[int], str | None] = SystemProcessInspector.start_time,
        evidence_options: Mapping[str, object] | None = None,
    ) -> None:
        self._evidence_options = dict(evidence_options or {})
        self._reader = reader
        self._workspaces_root = workspaces_root
        self._runs_root = runs_root
        self._supervisor = supervisor or HostProcessSupervisor()
        self._timeout = timeout_seconds
        self._environ = environ
        self._start_time = start_time

    def start(self, payload: Mapping[str, object], *, output: OutputReport | None = None) -> TrustedHostTurn:
        approval = self._reader.projection("approval", str(payload.get("approval_id")))
        if approval is None or approval["status"] != "granted" or approval["run_id"] != payload.get("run_id"):
            raise RunnerUnavailable("trusted_host launch has no granted operator approval")
        profile = self._reader.projection("agent_profile", str(payload.get("agent_profile_id")))
        if profile is None:
            raise RunnerUnavailable("agent profile is not connected")
        executable = Path(str(profile["executable"]))
        try:
            resolved = executable.resolve(strict=True)  # follows the current install
        except OSError:
            resolved = None
        if resolved is None or not resolved.is_file() or not os.access(resolved, os.X_OK):
            raise RunnerUnavailable(f"agent executable is no longer runnable: {executable}")

        workspace = self._workspace(str(payload["thread_id"]))
        launch = build_launch(profile, str(payload["text"]), workspace)
        evidence = RunEvidence(self._runs_root / str(payload["run_id"]), output, **self._evidence_options)
        try:
            running = self._supervisor.start(
                launch.argv,
                cwd=workspace,
                env=agent_environment(str(profile["driver"]), source=self._environ),
                inherit_environment=False,
                stdin=launch.stdin,
                on_output=evidence.write,
            )
        except OSError as error:
            evidence.close()
            raise RunnerUnavailable(f"agent launch failed: {error}") from error
        process = {
            "pid": running.process_id,
            "pgid": running.process_id,  # start_new_session: the child leads its group
            "started_at": self._start_time(running.process_id),
            "executable": str(resolved),  # what actually ran, for the record
            "workspace": str(workspace),
            "prompt_transport": launch.prompt_transport,
        }
        return TrustedHostTurn(running, process, evidence, self._timeout)

    def _workspace(self, thread_id: str) -> Path:
        thread = self._reader.projection("thread", thread_id)
        plan = self._reader.projection("plan", str(thread["plan_id"])) if thread else None
        project = self._reader.projection("project", str(plan["project_id"])) if plan else None
        if project is None:
            raise RunnerUnavailable("the run's project is not registered")
        checkout = Path(str(project["path"])).resolve()
        if plan.get("worktree_path"):
            workspace = Path(str(plan["worktree_path"])).resolve()
        else:
            # Until plan worktrees land (Phase 2), each plan works in its own copy.
            workspace = self._plan_copy(checkout, str(plan["id"]))
        if _inside(workspace, checkout) or _inside(checkout, workspace):
            raise RunnerUnavailable("trusted_host never runs in the project checkout")
        if not workspace.is_dir():
            raise RunnerUnavailable(f"workspace is unavailable: {workspace}")
        return workspace

    def _plan_copy(self, checkout: Path, plan_id: str) -> Path:
        root = self._workspaces_root.resolve()
        if _inside(root, checkout):
            raise RunnerUnavailable("the daemon state directory is inside the project checkout")
        target = root / plan_id / "workspace"
        if target.is_dir():
            return target
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        staging = Path(tempfile.mkdtemp(prefix=".copy-", dir=target.parent))
        try:
            shutil.copytree(
                checkout,
                staging / "workspace",
                symlinks=True,
                ignore=lambda current, names: [".odessus"] if Path(current) == checkout else [],
            )
            os.replace(staging / "workspace", target)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return target
