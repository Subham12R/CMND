from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import uuid
from dataclasses import dataclass, replace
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
from odessus.pty_process import PtyHostProcess
from odessus.models import (
    AgentCliProfile,
    ExecutionMode,
    IsolationMode,
    ManagedSession,
    ManagedSessionState,
    OutputCursor,
    OutputPage,
    PolicyDecision,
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
    evidence: EvidenceWriter
    source_hash: str
    sessions_root: Path
    timeout_seconds: float
    completed: threading.Event
    baseline: MerkleTree | None = None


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
        if runtime is not None:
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

    def _terminal_runtime(self, session_id: UUID) -> PtyHostProcess:
        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
        if runtime is None:
            raise ValueError("terminal session is not running")
        if not isinstance(runtime.process, PtyHostProcess):
            raise ValueError("session is not a terminal session")
        return runtime.process

    def terminal_write(self, session_id: UUID, data: bytes) -> int:
        return self._terminal_runtime(session_id).write(data)

    def terminal_resize(self, session_id: UUID, cols: int, rows: int) -> None:
        self._terminal_runtime(session_id).resize(cols, rows)

    def read_terminal(
        self,
        session_id: UUID,
        offset: int,
        max_bytes: int,
    ) -> tuple[bytes, int, bool]:
        """Raw terminal bytes from ``offset``; ``(data, next_offset, ended)``.

        A finished session replays its recorded transcript from evidence.
        """
        if offset < 0 or max_bytes <= 0:
            raise ValueError("invalid terminal read")
        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
        if runtime is not None and isinstance(runtime.process, PtyHostProcess):
            page = runtime.process.read_output(
                stdout_offset=offset, stderr_offset=0, max_bytes=max_bytes
            )
            return page.stdout, page.stdout_cursor, runtime.process.exited

        session = next((item for item in self.list_sessions() if item.id == session_id), None)
        if session is None:
            raise ValueError("managed session not found")
        if not (session.evidence_directory / "terminal.json").exists():
            raise ValueError("session is not a terminal session")
        try:
            transcript = (session.evidence_directory / "stdout.txt").read_bytes()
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
            runtime.evidence.record_event("process_cancelled", {"reason": reason})
            runtime.process.cancel()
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
