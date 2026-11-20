from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import shutil
import threading
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping, Protocol
from uuid import UUID

from odessus.control_store import (
    AgentCliProfileResult,
    ManagedSessionListResult,
    ManagedSessionResult,
)
from odessus.evidence import EvidenceWriter
from odessus.host_capabilities import HostBackendReport, host_backend as detect_host_backend
from odessus.host_process import (
    HostProcessOutput,
    HostProcessResult,
    HostProcessSupervisor,
    trusted_host_environment,
)
from odessus.agent_containers import AGENT_CONTAINERS, TASK_JSON, docker_option, isolated_argv
from odessus.container_runtime import resolve_container_runtime
from odessus.images import DockerImageError, resolve_docker_image
from odessus.pty_process import PtyHostProcess
from odessus.models import (
    AgentCliProfile,
    AgentProfileReadiness,
    ExecutionMode,
    IsolationMode,
    ManagedSession,
    ManagedSessionState,
    OutputCursor,
    OutputPage,
    PolicyDecision,
    NetworkAccess,
    TaskRequirements,
)
from odessus.policy import decide_trusted_host
from odessus.profiles import DiscoveredExecutable, ProfileService
from odessus.git_context import inspect_git
from odessus.merkle import DEFAULT_EXCLUDED_DIRECTORIES, MerkleTree
from odessus.workspace import (
    _excluded_relative_paths,
    create_workspace,
    hash_tree,
    is_secret_file_name,
)


DEFAULT_MAX_ACTIVE_SESSIONS = 4
MAX_OUTPUT_PAGE_BYTES = 8 * 1024


class ControlPlaneUnavailable(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class LaunchRequest:
    profile_id: UUID
    repository: Path
    prompt: str
    requirements: TaskRequirements
    timeout_seconds: float = 1800.0
    router_decision: Mapping[str, object] | None = None
    # Ask the agent CLI for JSON-lines output so clients can render it live.
    stream: bool = False
    # Run the agent's own terminal UI under a PTY the operator drives.
    interactive: bool = False
    # "trusted_host" (this Mac) or "docker" (proven allowlisted-egress path).
    isolation: str = "trusted_host"
    cols: int = 120
    rows: int = 32

    def validate(self) -> None:
        self.requirements.validate()
        if not self.repository.expanduser().resolve().is_dir():
            raise ValueError("repository must be an existing directory")
        if not self.interactive and not self.prompt.strip():
            raise ValueError("prompt must not be blank")
        if self.interactive and self.stream:
            raise ValueError("a terminal session cannot also be a streamed headless run")
        if self.isolation not in {"trusted_host", "docker"}:
            raise ValueError("isolation must be trusted_host or docker")
        if self.isolation == "docker" and self.interactive:
            raise ValueError("isolated runs are headless; terminals run on the trusted host")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.router_decision is not None:
            if not isinstance(self.router_decision, Mapping):
                raise ValueError("router_decision must be an object")
            try:
                encoded_router_decision = json.dumps(
                    self.router_decision,
                    separators=(",", ":"),
                    allow_nan=False,
                )
            except (TypeError, ValueError) as error:
                raise ValueError("router_decision must be JSON-serializable") from error
            if len(encoded_router_decision) > 8_192:
                raise ValueError("router_decision is too large")


@dataclass(frozen=True, slots=True)
class LaunchSessionResult:
    status: str  # running | blocked | unavailable | failed
    session: ManagedSession | None = None
    decision: PolicyDecision | None = None
    reason: str | None = None
    pane: str | None = None


class _RunningProcess(Protocol):
    @property
    def process_id(self) -> int: ...

    def read_output(
        self,
        *,
        stdout_offset: int,
        stderr_offset: int,
        max_bytes: int,
    ) -> HostProcessOutput: ...

    def wait(self, *, timeout_seconds: float) -> HostProcessResult: ...

    def cancel(self) -> bool: ...


class _ProcessSupervisor(Protocol):
    def start(
        self,
        argv: tuple[str, ...],
        *,
        cwd: Path,
        env: None = None,
    ) -> _RunningProcess: ...


class _Store(Protocol):
    def get_agent_profile(self, profile_id: UUID) -> AgentCliProfileResult: ...

    def save_agent_profile(self, profile: AgentCliProfile) -> AgentCliProfileResult: ...

    def reserve_managed_session(
        self,
        session: ManagedSession,
        *,
        max_active_sessions: int,
    ) -> ManagedSessionResult: ...

    def mark_managed_session_running(
        self,
        session_id: UUID,
        *,
        process_id: int,
    ) -> ManagedSessionResult: ...

    def finish_managed_session(
        self,
        session_id: UUID,
        *,
        state: ManagedSessionState,
    ) -> ManagedSessionResult: ...

    def cancel_managed_session(self, session_id: UUID) -> ManagedSessionResult: ...

    def list_managed_sessions(self) -> ManagedSessionListResult: ...


@dataclass(slots=True)
class _RuntimeSession:
    session: ManagedSession
    process: _RunningProcess
    evidence: EvidenceWriter | None
    source_hash: str
    sessions_root: Path
    timeout_seconds: float
    completed: threading.Event
    baseline: MerkleTree | None = None
    main_name: str = "agent"
    # Additional agents sharing this session's working copy, keyed by pane id.
    panes: dict[str, "_Pane"] = field(default_factory=dict)
    closing: bool = False
    # Docker-isolated run supervised as `odessus run`; its own SessionRunner
    # owns the evidence directory, so output is read from evidence files.
    isolated: bool = False
    task_file: Path | None = None


@dataclass(slots=True)
class _Pane:
    pane_id: str
    profile_id: UUID
    name: str
    process: PtyHostProcess


MAX_PANES = 6
MAIN_PANE = "0"


# The original repository is a tripwire, not a boundary: trusted-host agents can
# reach it. Watch everything an agent could abuse (including .git/config and
# .git/hooks) but not git's own bookkeeping or Finder metadata, which change
# whenever the operator runs git or opens a folder and would otherwise fail
# every session that overlaps normal work.
_SOURCE_WATCH_EXCLUDED_DIRECTORIES = DEFAULT_EXCLUDED_DIRECTORIES - {".git"}
_SOURCE_WATCH_EXCLUDED_RELATIVE = frozenset({
    ".git/objects",
    ".git/refs",
    ".git/logs",
    ".git/index",
    ".git/index.lock",
    ".git/FETCH_HEAD",
    ".git/ORIG_HEAD",
    ".git/COMMIT_EDITMSG",
    ".git/lfs",
})
_IGNORED_SOURCE_NAMES = frozenset({".DS_Store"})


def _fingerprint(root: Path, sessions_root: Path) -> MerkleTree:
    excluded = {
        path.as_posix() for path in _excluded_relative_paths(root, sessions_root)
    }
    return MerkleTree.build(
        root,
        excluded_directories=_SOURCE_WATCH_EXCLUDED_DIRECTORIES,
        exclude_relative=frozenset(excluded) | _SOURCE_WATCH_EXCLUDED_RELATIVE,
        exclude_secrets=False,
    )


def _meaningful(paths: tuple[str, ...]) -> list[str]:
    return [path for path in paths if Path(path).name not in _IGNORED_SOURCE_NAMES]


def isolated_outcome_state(process_status: str, outcome: Mapping[str, object]) -> ManagedSessionState:
    """Completed only if the run succeeded, the original repository is
    unchanged and cleanup was clean, exactly as `odessus run` reports it."""
    result = outcome.get("result")
    succeeded = isinstance(result, Mapping) and result.get("status") == "succeeded"
    if (
        process_status == "completed"
        and succeeded
        and outcome.get("original_unchanged") is True
        and outcome.get("cleanup_status") == "clean"
    ):
        return ManagedSessionState.COMPLETED
    return ManagedSessionState.FAILED


class ControlPlane:
    """Operator-owned seam for profiles and trusted-host session lifecycle."""

    def __init__(
        self,
        *,
        store: _Store,
        sessions_root: Path,
        profile_service: ProfileService | None = None,
        supervisor: _ProcessSupervisor | None = None,
        max_active_sessions: int = DEFAULT_MAX_ACTIVE_SESSIONS,
    ) -> None:
        if max_active_sessions <= 0:
            raise ValueError("max_active_sessions must be positive")
        self._store = store
        self._sessions_root = sessions_root.expanduser().resolve()
        self._profiles = profile_service or ProfileService()
        self._supervisor = supervisor or HostProcessSupervisor()
        self._max_active_sessions = max_active_sessions
        self._runtime_sessions: dict[UUID, _RuntimeSession] = {}
        self._runtime_lock = threading.Lock()

    def discover_profiles(
        self,
        custom_executable: Path | None = None,
    ) -> tuple[DiscoveredExecutable, ...]:
        return self._profiles.discover(custom_executable)

    def probe_profile(self, profile_id: UUID) -> AgentCliProfile:
        profile = self._load_profile(profile_id)
        probed = self._profiles.probe(profile)
        return self._save_profile(probed)

    def connect_profile(
        self,
        profile: AgentCliProfile,
        *,
        operator_confirmation: bool,
    ) -> AgentCliProfile:
        connected = self._profiles.connect(
            profile,
            operator_confirmation=operator_confirmation,
        )
        return self._save_profile(connected)

    def host_backend(self) -> HostBackendReport:
        """Return the shared local backend readiness report."""
        return detect_host_backend()

    def list_sessions(self) -> tuple[ManagedSession, ...]:
        result = self._store.list_managed_sessions()
        if not result.available:
            raise ControlPlaneUnavailable(result.reason or "control store unavailable")
        if result.reason:
            raise ValueError(result.reason)
        return result.sessions

    def read_session_output(
        self,
        session_id: UUID,
        cursor: OutputCursor,
    ) -> OutputPage:
        cursor.validate()
        sessions = self.list_sessions()
        session = next((item for item in sessions if item.id == session_id), None)
        if session is None:
            raise ValueError("managed session not found")

        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
        if runtime is not None and not runtime.isolated:
            output = runtime.process.read_output(
                stdout_offset=cursor.stdout,
                stderr_offset=cursor.stderr,
                max_bytes=MAX_OUTPUT_PAGE_BYTES,
            )
            page = OutputPage(
                session_id=session_id,
                stdout=output.stdout.decode("utf-8", errors="replace"),
                stderr=output.stderr.decode("utf-8", errors="replace"),
                cursor=OutputCursor(
                    stdout=output.stdout_cursor,
                    stderr=output.stderr_cursor,
                ),
                complete=runtime.completed.is_set(),
                output_truncated=output.output_truncated,
            )
            page.validate()
            return page

        page = self._read_evidence_output(
            session,
            cursor,
            complete=session.state
            in {
                ManagedSessionState.COMPLETED,
                ManagedSessionState.FAILED,
                ManagedSessionState.CANCELLED,
                ManagedSessionState.EXPIRED,
            },
        )
        page.validate()
        return page

    def launch_session(
        self,
        request: LaunchRequest,
        *,
        trusted_host_confirmation: bool,
    ) -> LaunchSessionResult:
        request.validate()
        repository = request.repository.expanduser().resolve()

        profile_result = self._store.get_agent_profile(request.profile_id)
        if not profile_result.available:
            return LaunchSessionResult(
                status="unavailable",
                reason=profile_result.reason or "control store unavailable",
            )
        if profile_result.profile is None:
            return LaunchSessionResult(
                status="blocked",
                reason=profile_result.reason or "agent profile not found",
            )
        profile = profile_result.profile
        if request.isolation == "docker":
            return self._launch_isolated(request, profile, repository)
        decision = decide_trusted_host(
            request.requirements,
            profile,
            launch_acknowledged=trusted_host_confirmation,
        )
        if decision.selected_backend.value != "trusted_host":
            return LaunchSessionResult(
                status="blocked",
                decision=decision,
                reason="; ".join(decision.reasons),
            )

        session_id = uuid.uuid4()
        session_directory = self._sessions_root / str(session_id)
        session = ManagedSession(
            id=session_id,
            profile_id=profile.id,
            repository=repository,
            workspace=session_directory / "workspace",
            prompt_digest=hashlib.sha256(request.prompt.encode("utf-8")).hexdigest(),
            execution_mode=ExecutionMode.TRUSTED_HOST,
            isolation_mode=IsolationMode.TRUSTED_HOST,
            evidence_directory=session_directory / "evidence",
        )
        reserved = self._store.reserve_managed_session(
            session,
            max_active_sessions=self._max_active_sessions,
        )
        if not reserved.available:
            return LaunchSessionResult(
                status="unavailable",
                decision=decision,
                reason=reserved.reason or "control store unavailable",
            )
        if reserved.session is None:
            return LaunchSessionResult(
                status="blocked",
                decision=decision,
                reason=reserved.reason or "session reservation refused",
            )

        try:
            self._sessions_root.mkdir(parents=True, mode=0o700, exist_ok=True)
            snapshot = create_workspace(repository, sessions_root=self._sessions_root)
            snapshot.workspace_root.parent.rename(session_directory)
            evidence = EvidenceWriter(session.evidence_directory)
            evidence.record_event(
                "session_launch_requested",
                {
                    "session_id": str(session.id),
                    "profile_id": str(profile.id),
                    "prompt_digest": session.prompt_digest,
                    "execution_mode": ExecutionMode.TRUSTED_HOST,
                    "isolation_mode": IsolationMode.TRUSTED_HOST,
                },
            )
            evidence.write_json("decision.json", decision)
            baseline = self._record_baseline(repository, evidence, self._sessions_root)
            if request.router_decision is not None:
                evidence.write_json("router.json", dict(request.router_decision))
                recommended_profile_id = request.router_decision.get("recommended_profile_id")
                evidence.record_event(
                    "router_recommendation",
                    {
                        "recommended_profile_id": recommended_profile_id
                        if isinstance(recommended_profile_id, str)
                        else None,
                    },
                )
            if request.interactive:
                argv = self._profiles.render_interactive_argv(profile, prompt=request.prompt)
                evidence.write_json(
                    "terminal.json",
                    {"interactive": True, "cols": request.cols, "rows": request.rows},
                )
                process = PtyHostProcess(
                    argv,
                    cwd=session.workspace,
                    env=trusted_host_environment(os.environ),
                    cols=request.cols,
                    rows=request.rows,
                )
            else:
                argv = self._profiles.render_launch_argv(
                    profile,
                    prompt=request.prompt,
                    workspace=session.workspace,
                    stream=request.stream,
                )
                process = self._supervisor.start(argv, cwd=session.workspace, env=None)
        except Exception:
            self._finish_failed_launch(session)
            return LaunchSessionResult(
                status="failed",
                session=session,
                decision=decision,
                reason="trusted-host process launch failed",
            )

        started = self._store.mark_managed_session_running(
            session.id,
            process_id=process.process_id,
        )
        if not started.available or started.reason:
            process.cancel()
            process.wait(timeout_seconds=min(request.timeout_seconds, 2.0))
            self._finish_failed_launch(session)
            return LaunchSessionResult(
                status="unavailable" if not started.available else "failed",
                session=session,
                decision=decision,
                reason=started.reason or "control store unavailable after process start",
            )

        running_session = replace(
            session,
            state=ManagedSessionState.RUNNING,
            process_id=process.process_id,
        )
        runtime = _RuntimeSession(
            session=running_session,
            process=process,
            evidence=evidence,
            source_hash=snapshot.source_hash,
            sessions_root=self._sessions_root,
            timeout_seconds=request.timeout_seconds,
            completed=threading.Event(),
            baseline=baseline,
            main_name=profile.display_name,
        )
        with self._runtime_lock:
            self._runtime_sessions[session.id] = runtime
        threading.Thread(
            target=self._complete_session,
            args=(runtime,),
            name=f"odessus-session-{session.id}",
            daemon=True,
        ).start()
        return LaunchSessionResult(
            status="running",
            session=running_session,
            decision=decision,
        )

    def shutdown(self) -> None:
        """Cancel all in-process sessions before the control plane exits."""
        with self._runtime_lock:
            session_ids = tuple(self._runtime_sessions)
        for session_id in session_ids:
            try:
                self.cancel_session(session_id, "control plane stopped")
            except (ControlPlaneUnavailable, ValueError):
                with self._runtime_lock:
                    runtime = self._runtime_sessions.get(session_id)
                if runtime is not None:
                    runtime.process.cancel()

    # MARK: terminal sessions

    def _terminal_runtime(self, session_id: UUID, pane: str = MAIN_PANE) -> PtyHostProcess:
        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
            extra = runtime.panes.get(pane) if runtime is not None else None
        if runtime is None:
            raise ValueError("terminal session is not running")
        if not isinstance(runtime.process, PtyHostProcess):
            raise ValueError("session is not a terminal session")
        if pane == MAIN_PANE:
            return runtime.process
        if extra is None:
            raise ValueError("agent pane not found")
        return extra.process

    def terminal_write(self, session_id: UUID, data: bytes, pane: str = MAIN_PANE) -> int:
        return self._terminal_runtime(session_id, pane).write(data)

    def terminal_resize(self, session_id: UUID, cols: int, rows: int, pane: str = MAIN_PANE) -> None:
        self._terminal_runtime(session_id, pane).resize(cols, rows)

    def add_agent(
        self,
        session_id: UUID,
        profile_id: UUID,
        *,
        prompt: str,
        cols: int,
        rows: int,
        trusted_host_confirmation: bool,
    ) -> LaunchSessionResult:
        """Start another agent CLI in a running terminal session's working copy.

        The same trusted-host policy applies as for a launch; every agent that
        joins or leaves is recorded in the session's evidence chain.
        """
        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
        if runtime is None or not isinstance(runtime.process, PtyHostProcess):
            return LaunchSessionResult(status="blocked", reason="agents can only join a running terminal session")
        profile_result = self._store.get_agent_profile(profile_id)
        if not profile_result.available:
            return LaunchSessionResult(status="unavailable", reason=profile_result.reason or "control store unavailable")
        if profile_result.profile is None:
            return LaunchSessionResult(status="blocked", reason="agent profile not found")
        profile = profile_result.profile
        decision = decide_trusted_host(
            TaskRequirements(network=NetworkAccess.HOST_DEFAULT, agent_cli=True),
            profile,
            launch_acknowledged=trusted_host_confirmation,
        )
        if decision.selected_backend.value != "trusted_host":
            return LaunchSessionResult(status="blocked", decision=decision, reason="; ".join(decision.reasons))

        argv = self._profiles.render_interactive_argv(profile, prompt=prompt)
        with self._runtime_lock:
            if runtime.closing or runtime.process.exited:
                return LaunchSessionResult(status="blocked", reason="the session is finishing")
            if len(runtime.panes) + 1 >= MAX_PANES:
                return LaunchSessionResult(status="blocked", reason=f"at most {MAX_PANES} agents per session")
            pane_id = str(max((int(key) for key in runtime.panes), default=0) + 1)
            try:
                process = PtyHostProcess(
                    argv,
                    cwd=runtime.session.workspace,
                    env=trusted_host_environment(os.environ),
                    cols=cols,
                    rows=rows,
                )
            except (OSError, ValueError) as error:
                return LaunchSessionResult(status="failed", decision=decision, reason=f"agent launch failed: {error}")
            runtime.panes[pane_id] = _Pane(pane_id, profile.id, profile.display_name, process)
        runtime.evidence.record_event(
            "agent_joined",
            {"pane": pane_id, "profile_id": str(profile.id), "name": profile.display_name,
             "process_id": process.process_id},
        )
        return LaunchSessionResult(status="running", session=runtime.session, decision=decision, pane=pane_id)

    def close_agent(self, session_id: UUID, pane: str) -> None:
        if pane == MAIN_PANE:
            raise ValueError("stop the session to end its first agent")
        self._terminal_runtime(session_id, pane).cancel()

    def session_panes(self, session_id: UUID) -> list[dict[str, object]]:
        """Every agent in a terminal session with a herdr-style status."""
        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
            extras = list(runtime.panes.values()) if runtime is not None else []
        if runtime is not None and isinstance(runtime.process, PtyHostProcess):
            panes = [{
                "pane": MAIN_PANE, "profile_id": str(runtime.session.profile_id), "name": runtime.main_name,
                "status": runtime.process.activity(), "exit_code": runtime.process.exit_code,
            }]
            panes += [{
                "pane": pane.pane_id, "profile_id": str(pane.profile_id), "name": pane.name,
                "status": pane.process.activity(), "exit_code": pane.process.exit_code,
            } for pane in extras]
            return panes
        session = next((item for item in self.list_sessions() if item.id == session_id), None)
        if session is None:
            raise ValueError("managed session not found")
        if not (session.evidence_directory / "terminal.json").exists():
            raise ValueError("session is not a terminal session")
        try:
            recorded = json.loads((session.evidence_directory / "panes.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            recorded = [{"pane": MAIN_PANE, "profile_id": str(session.profile_id), "name": "agent"}]
        return [{**pane, "status": "done"} for pane in recorded if isinstance(pane, dict)]

    def _finish_panes(self, runtime: "_RuntimeSession", evidence: EvidenceWriter) -> None:
        """The session's working copy stays until its last agent exits."""
        with self._runtime_lock:
            runtime.closing = True
            panes = list(runtime.panes.values())
        summary = [{"pane": MAIN_PANE, "profile_id": str(runtime.session.profile_id), "name": runtime.main_name}]
        for pane in panes:
            result = pane.process.wait(timeout_seconds=runtime.timeout_seconds)
            evidence.write_text_file(f"terminal-{pane.pane_id}.txt", result.stdout)
            evidence.record_event(
                "agent_exited",
                {"pane": pane.pane_id, "status": result.status, "exit_code": result.exit_code,
                 "bytes_written": pane.process.input_bytes},
            )
            summary.append({"pane": pane.pane_id, "profile_id": str(pane.profile_id), "name": pane.name,
                            "exit_code": result.exit_code})
        if isinstance(runtime.process, PtyHostProcess):
            evidence.write_json("panes.json", summary)

    def read_terminal(
        self,
        session_id: UUID,
        offset: int,
        max_bytes: int,
        pane: str = MAIN_PANE,
    ) -> tuple[bytes, int, bool]:
        """Raw terminal bytes from ``offset``; ``(data, next_offset, ended)``.

        A finished session replays its recorded transcript from evidence.
        """
        if offset < 0 or max_bytes <= 0:
            raise ValueError("invalid terminal read")
        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
        if runtime is not None and isinstance(runtime.process, PtyHostProcess):
            process = runtime.process if pane == MAIN_PANE else (
                runtime.panes[pane].process if pane in runtime.panes else None
            )
            if process is None:
                raise ValueError("agent pane not found")
            page = process.read_output(stdout_offset=offset, stderr_offset=0, max_bytes=max_bytes)
            return page.stdout, page.stdout_cursor, process.exited

        session = next((item for item in self.list_sessions() if item.id == session_id), None)
        if session is None:
            raise ValueError("managed session not found")
        if not (session.evidence_directory / "terminal.json").exists():
            raise ValueError("session is not a terminal session")
        try:
            if pane != MAIN_PANE and not pane.isdigit():
                raise ValueError("agent pane not found")
            name = "stdout.txt" if pane == MAIN_PANE else f"terminal-{pane}.txt"
            transcript = (session.evidence_directory / name).read_bytes()
        except OSError:
            transcript = b""
        ended = session.state in {
            ManagedSessionState.COMPLETED,
            ManagedSessionState.FAILED,
            ManagedSessionState.CANCELLED,
            ManagedSessionState.EXPIRED,
        }
        chunk = transcript[offset : offset + max_bytes]
        return chunk, offset + len(chunk), ended and offset + len(chunk) >= len(transcript)

    def cancel_session(self, session_id: UUID, reason: str) -> ManagedSession:
        if not reason.strip() or len(reason) > 500:
            raise ValueError("cancellation reason must contain at most 500 characters")
        sessions = self.list_sessions()
        session = next((item for item in sessions if item.id == session_id), None)
        if session is None:
            raise ValueError("managed session not found")

        cancelled = self._store.cancel_managed_session(session_id)
        if not cancelled.available:
            raise ControlPlaneUnavailable(cancelled.reason or "control store unavailable")
        if cancelled.reason:
            raise ValueError(cancelled.reason)

        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
        if runtime is not None:
            if runtime.evidence is not None:
                runtime.evidence.record_event("process_cancelled", {"reason": reason})
            with self._runtime_lock:
                runtime.closing = True
                panes = list(runtime.panes.values())
            for pane in panes:
                pane.process.cancel()
            runtime.process.cancel()
            if runtime.isolated:
                self._remove_labelled_docker_objects(runtime.session.id.hex)
            runtime.completed.wait(timeout=min(runtime.timeout_seconds, 2.0))
        return replace(
            session,
            state=ManagedSessionState.CANCELLED,
            process_id=None,
        )

    def _load_profile(self, profile_id: UUID) -> AgentCliProfile:
        result = self._store.get_agent_profile(profile_id)
        if not result.available:
            raise ControlPlaneUnavailable(result.reason or "control store unavailable")
        if result.profile is None:
            raise ValueError(result.reason or "agent profile not found")
        return result.profile

    def _save_profile(self, profile: AgentCliProfile) -> AgentCliProfile:
        result = self._store.save_agent_profile(profile)
        if not result.available:
            raise ControlPlaneUnavailable(result.reason or "control store unavailable")
        if result.profile is None:
            raise ValueError(result.reason or "agent profile was not saved")
        return result.profile

    @staticmethod
    def _read_evidence_stream(
        path: Path,
        offset: int,
        base: int,
        limit: int,
    ) -> tuple[bytes, int]:
        start = max(offset, base)
        try:
            with path.open("rb") as stream:
                stream.seek(start - base)
                chunk = stream.read(limit)
        except OSError:
            return b"", start
        return chunk, start + len(chunk)

    @staticmethod
    def _evidence_output_bases(directory: Path) -> tuple[int, int]:
        try:
            result = json.loads(
                (directory / "result.json").read_text(encoding="utf-8")
            )
        except (OSError, TypeError, ValueError):
            return 0, 0
        if not isinstance(result, dict):
            return 0, 0
        stdout_base = result.get("stdout_base", 0)
        stderr_base = result.get("stderr_base", 0)
        if (
            not isinstance(stdout_base, int)
            or isinstance(stdout_base, bool)
            or stdout_base < 0
            or not isinstance(stderr_base, int)
            or isinstance(stderr_base, bool)
            or stderr_base < 0
        ):
            return 0, 0
        return stdout_base, stderr_base

    def _read_evidence_output(
        self,
        session: ManagedSession,
        cursor: OutputCursor,
        *,
        complete: bool,
    ) -> OutputPage:
        stdout_base, stderr_base = self._evidence_output_bases(
            session.evidence_directory
        )
        remaining = MAX_OUTPUT_PAGE_BYTES
        stdout, stdout_cursor = self._read_evidence_stream(
            session.evidence_directory / "stdout.txt",
            cursor.stdout,
            stdout_base,
            remaining,
        )
        remaining -= len(stdout)
        stderr, stderr_cursor = self._read_evidence_stream(
            session.evidence_directory / "stderr.txt",
            cursor.stderr,
            stderr_base,
            remaining,
        )
        output_truncated = False
        try:
            result = json.loads(
                (session.evidence_directory / "result.json").read_text(
                    encoding="utf-8"
                )
            )
            if isinstance(result, dict):
                output_truncated = result.get("output_truncated") is True
        except (OSError, TypeError, ValueError):
            pass
        return OutputPage(
            session_id=session.id,
            stdout=stdout.decode("utf-8", errors="replace"),
            stderr=stderr.decode("utf-8", errors="replace"),
            cursor=OutputCursor(stdout=stdout_cursor, stderr=stderr_cursor),
            complete=complete,
            output_truncated=output_truncated,
        )

    @staticmethod
    def _record_baseline(
        repository: Path,
        evidence: EvidenceWriter,
        sessions_root: Path,
    ) -> MerkleTree | None:
        """Bind the session to its git context and fingerprint the source.

        Best effort: evidence must never fail a launch.
        """
        try:
            context = inspect_git(repository)
            if context is not None:
                evidence.write_json("git_context.json", context.document())
        except Exception as error:
            evidence.record_event(
                "evidence_degraded", {"stage": "git_context", "error": type(error).__name__}
            )
        try:
            return _fingerprint(repository, sessions_root)
        except Exception as error:
            evidence.record_event(
                "evidence_degraded", {"stage": "fingerprint", "error": type(error).__name__}
            )
            return None

    @staticmethod
    def _record_tree_changes(
        runtime: "_RuntimeSession",
        evidence: EvidenceWriter,
    ) -> list[str] | None:
        """Write what the agent changed in its copy and what changed in the original.

        Returns the meaningful original-repository changes, or ``None`` when the
        comparison could not be made (the caller then falls back to the hash).
        """
        baseline = runtime.baseline
        if baseline is None:
            return None
        try:
            workspace_after = _fingerprint(runtime.session.workspace, runtime.sessions_root)
            source_after = _fingerprint(runtime.session.repository, runtime.sessions_root)
        except Exception as error:
            evidence.record_event(
                "evidence_degraded", {"stage": "fingerprint", "error": type(error).__name__}
            )
            return None
        # Secret-named files are never copied into the workspace, so their
        # absence there is not an agent change.
        agent = {
            kind: [path for path in paths if not is_secret_file_name(Path(path).name)]
            for kind, paths in baseline.diff(workspace_after).document().items()
        }
        agent.update(root_before=baseline.root_hash, root_after=workspace_after.root_hash)
        evidence.write_json("changes.json", agent)

        original = baseline.diff(source_after)
        changed = sorted(
            set(_meaningful(original.added))
            | set(_meaningful(original.removed))
            | set(_meaningful(original.modified))
        )
        evidence.write_json(
            "source_changes.json",
            {**original.document(), "meaningful": changed},
        )
        if changed:
            evidence.record_event(
                "original_repository_changed",
                {"paths": changed[:20], "count": len(changed)},
            )
        return changed

    # MARK: isolated (Docker) sessions

    def _launch_isolated(
        self,
        request: LaunchRequest,
        profile: AgentCliProfile,
        repository: Path,
    ) -> LaunchSessionResult:
        if profile.readiness != AgentProfileReadiness.CONNECTED:
            return LaunchSessionResult(status="blocked", reason="agent profile is not connected")
        option = docker_option(profile.display_name)
        if not option.available:
            reason = option.reason or "Docker isolation is unavailable"
            return LaunchSessionResult(status="blocked", reason=f"{reason}" + (f" ({option.fix})" if option.fix else ""))
        spec = AGENT_CONTAINERS[profile.display_name.lower()]
        runtime_report = resolve_container_runtime()
        try:
            image = resolve_docker_image(spec.image, docker_prefix=runtime_report.docker_prefix)
        except DockerImageError as error:
            return LaunchSessionResult(status="blocked", reason=str(error))

        session_id = uuid.uuid4()
        session_directory = self._sessions_root / session_id.hex
        session = ManagedSession(
            id=session_id,
            profile_id=profile.id,
            repository=repository,
            workspace=session_directory / "workspace",
            prompt_digest=hashlib.sha256(request.prompt.encode("utf-8")).hexdigest(),
            execution_mode=ExecutionMode.ISOLATED,
            isolation_mode=IsolationMode.DOCKER,
            evidence_directory=session_directory,
        )
        reserved = self._store.reserve_managed_session(session, max_active_sessions=self._max_active_sessions)
        if not reserved.available:
            return LaunchSessionResult(status="unavailable", reason=reserved.reason or "control store unavailable")
        if reserved.session is None:
            return LaunchSessionResult(status="blocked", reason=reserved.reason or "session reservation refused")

        self._sessions_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        task_file = self._sessions_root / f"{session_id.hex}.task.json"
        task_file.write_text(TASK_JSON, encoding="utf-8")
        argv = isolated_argv(
            python=sys.executable, spec=spec, repository=repository, prompt=request.prompt,
            task_file=task_file, sessions_root=self._sessions_root, session_hex=session_id.hex,
            image_reference=image.reference,
        )
        timeout = 600.0
        try:
            process = self._supervisor.start(
                argv,
                cwd=self._sessions_root,
                env={
                    "ODESSUS_DOCKER_TIMEOUT_SECONDS": str(int(timeout)),
                    "ODESSUS_DOCKER_MEMORY_MB": "1536",
                },
            )
        except Exception:
            task_file.unlink(missing_ok=True)
            self._store.finish_managed_session(session_id, state=ManagedSessionState.FAILED)
            return LaunchSessionResult(status="failed", session=session, reason="isolated launch failed")

        started = self._store.mark_managed_session_running(session_id, process_id=process.process_id)
        if not started.available or started.reason:
            process.cancel()
            return LaunchSessionResult(status="failed", session=session,
                                       reason=started.reason or "control store unavailable after start")
        running = replace(session, state=ManagedSessionState.RUNNING, process_id=process.process_id)
        runtime = _RuntimeSession(
            session=running, process=process, evidence=None, source_hash="",
            sessions_root=self._sessions_root, timeout_seconds=timeout + 120,
            completed=threading.Event(), main_name=profile.display_name,
            isolated=True, task_file=task_file,
        )
        with self._runtime_lock:
            self._runtime_sessions[session_id] = runtime
        threading.Thread(target=self._complete_isolated, args=(runtime,),
                         name=f"odessus-isolated-{session_id}", daemon=True).start()
        return LaunchSessionResult(status="running", session=running)

    def _complete_isolated(self, runtime: "_RuntimeSession") -> None:
        state = ManagedSessionState.FAILED
        try:
            result = runtime.process.wait(timeout_seconds=runtime.timeout_seconds)
            outcome: dict[str, object] = {}
            try:
                parsed = json.loads(result.stdout or "{}")
                outcome = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                pass
            state = isolated_outcome_state(result.status, outcome)
            exit_status = outcome.get("result", {}).get("status") if isinstance(outcome.get("result"), dict) else None
            evidence = EvidenceWriter(runtime.session.evidence_directory)
            evidence.record_event("isolated_run_finished", {
                "status": result.status, "exit_code": result.exit_code, "exit_status": exit_status,
            })
            if result.status != "completed" and result.stderr:
                evidence.write_text_file("launcher_stderr.txt", result.stderr)
        except Exception:
            state = ManagedSessionState.FAILED
        finally:
            if runtime.task_file is not None:
                runtime.task_file.unlink(missing_ok=True)
            self._store.finish_managed_session(runtime.session.id, state=state)
            with self._runtime_lock:
                self._runtime_sessions.pop(runtime.session.id, None)
            runtime.completed.set()

    @staticmethod
    def _remove_labelled_docker_objects(session_hex: str) -> None:
        """Remove exactly this session's containers and network after a cancel."""
        report = resolve_container_runtime()
        if not report.available:
            return
        docker = list(report.docker_prefix)
        label = f"label=odessus.session={session_hex}"
        try:
            ids = subprocess.run([*docker, "ps", "-aq", "--filter", label], capture_output=True,
                                 text=True, timeout=10).stdout.split()
            if ids:
                subprocess.run([*docker, "rm", "-f", *ids], capture_output=True, timeout=30)
            networks = subprocess.run([*docker, "network", "ls", "-q", "--filter", label], capture_output=True,
                                      text=True, timeout=10).stdout.split()
            if networks:
                subprocess.run([*docker, "network", "rm", *networks], capture_output=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass

    def _finish_failed_launch(self, session: ManagedSession) -> None:
        self._store.finish_managed_session(
            session.id,
            state=ManagedSessionState.FAILED,
        )
        shutil.rmtree(session.workspace.parent, ignore_errors=True)

    def _complete_session(self, runtime: _RuntimeSession) -> None:
        state = ManagedSessionState.FAILED
        original_unchanged = False
        evidence = runtime.evidence
        try:
            result = runtime.process.wait(timeout_seconds=runtime.timeout_seconds)
            if isinstance(runtime.process, PtyHostProcess):
                # Input is not logged separately, only its size. Echoed typing
                # is part of the screen transcript like any other output.
                evidence.record_event(
                    "terminal_input", {"bytes_written": runtime.process.input_bytes}
                )
            evidence.write_text_file("stdout.txt", result.stdout)
            self._finish_panes(runtime, evidence)
            evidence.write_text_file("stderr.txt", result.stderr)
            source_changes = self._record_tree_changes(runtime, evidence)
            if source_changes is not None:
                original_unchanged = not source_changes
            else:
                try:
                    original_unchanged = (
                        hash_tree(
                            runtime.session.repository,
                            sessions_root=runtime.sessions_root,
                        )
                        == runtime.source_hash
                    )
                except OSError:
                    original_unchanged = False
            if result.status == "completed" and original_unchanged:
                state = ManagedSessionState.COMPLETED
            evidence.record_event(
                "process_finished",
                {
                    "process_id": result.process_id,
                    "status": result.status,
                    "exit_code": result.exit_code,
                    "output_truncated": result.output_truncated,
                    "original_unchanged": original_unchanged,
                },
            )
            evidence.write_json(
                "result.json",
                {
                    "status": result.status,
                    "exit_code": result.exit_code,
                    "reason": result.reason,
                    "output_truncated": result.output_truncated,
                    "stdout_base": result.stdout_base,
                    "stderr_base": result.stderr_base,
                    "original_unchanged": original_unchanged,
                },
            )
        except Exception as error:
            evidence.record_event(
                "process_supervision_failed",
                {"error_type": type(error).__name__},
            )
        finally:
            try:
                shutil.rmtree(runtime.session.workspace)
                evidence.record_event("cleanup_finished", {"status": "clean"})
            except OSError:
                state = ManagedSessionState.FAILED
                evidence.record_event("cleanup_failed", {"status": "incomplete"})
            self._store.finish_managed_session(runtime.session.id, state=state)
            with self._runtime_lock:
                self._runtime_sessions.pop(runtime.session.id, None)
            runtime.completed.set()
