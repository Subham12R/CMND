from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Mapping, Protocol, Sequence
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
from odessus.agent_containers import (
    AGENT_CONTAINERS,
    AGENT_PROVIDER_HOSTS,
    TASK_JSON,
    AgentContainer,
    docker_option,
    isolated_argv,
    sbx_option,
)
from odessus.container_runtime import resolve_container_runtime
from odessus.docker_sandbox_executor import remove_session_sandboxes
from odessus.images import DockerImageError, resolve_docker_image
from odessus.pty_process import PtyHostProcess
from odessus.models import (
    AgentCliProfile,
    AgentProfileReadiness,
    CustomPolicyNeeds,
    ExecutionMode,
    ExecutionPreset,
    IsolationMode,
    ManagedSession,
    ManagedSessionState,
    OutputCursor,
    OutputPage,
    PolicyDecision,
    NetworkAccess,
    TaskRequirements,
)
from odessus.policy import decide_trusted_host, decide_with_preset
from odessus.profiles import DiscoveredExecutable, ProfileService
from odessus.git_context import inspect_git
from odessus.merkle import DEFAULT_EXCLUDED_DIRECTORIES, ErrorRecord, MerkleTree
from odessus.session_memory import (
    SessionMemory,
    StageRecord,
    install_workspace_harness_skill,
    save_tree_snapshot,
)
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
class StageSpec:
    profile_id: UUID
    prompt: str = ""
    interactive: bool = False
    name: str | None = None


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
    # "trusted_host", "docker", or "docker_sandbox".
    isolation: str = "trusted_host"
    cols: int = 120
    rows: int = 32
    preset: str = "auto_route"
    sbx_mode: str = "direct_mount"
    custom_needs: CustomPolicyNeeds | None = None

    def validate(self) -> None:
        self.requirements.validate()
        if not self.repository.expanduser().resolve().is_dir():
            raise ValueError("repository must be an existing directory")
        if not self.interactive and not self.prompt.strip():
            raise ValueError("prompt must not be blank")
        if self.interactive and self.stream:
            raise ValueError("a terminal session cannot also be a streamed headless run")
        if self.isolation not in {"trusted_host", "docker", "docker_sandbox"}:
            raise ValueError("isolation must be trusted_host, docker, or docker_sandbox")
        if self.isolation in {"docker", "docker_sandbox"} and self.interactive:
            raise ValueError("isolated runs are headless; terminals run on the trusted host")
        if self.sbx_mode not in {"direct_mount", "clone"}:
            raise ValueError("sbx_mode must be direct_mount or clone")
        if self.custom_needs is not None:
            self.custom_needs.validate()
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

    def delete_managed_session(self, session_id: UUID) -> ManagedSessionResult: ...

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
    stage_lock: threading.RLock = field(default_factory=threading.RLock)
    memory: SessionMemory | None = None
    memory_baseline: MerkleTree | None = None
    current_tree: MerkleTree | None = None
    harness_session_ids: dict[str, str] = field(default_factory=dict)
    closed_panes: set[str] = field(default_factory=set)
    pipeline_stages: list[StageSpec] = field(default_factory=list)
    stage_history_panes: list[dict[str, object]] = field(default_factory=list)
    current_stage_index: int = 0
    isolation_kind: str = "trusted_host"
    sbx_mode: str = "direct_mount"
    pipeline_interactive: bool = False
    pipeline_cols: int = 120
    pipeline_rows: int = 32
    pipeline_objective: str = ""
    last_merkle_sync_at: float = 0.0


@dataclass(slots=True)
class _Pane:
    pane_id: str
    profile_id: UUID
    name: str
    process: PtyHostProcess


MAX_PANES = 12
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
        if request.isolation == "docker_sandbox":
            return self._launch_docker_sandbox(request, profile, repository)
        if request.preset != "auto_route":
            decision = decide_with_preset(
                ExecutionPreset(request.preset),
                request.requirements,
                agent_profile=profile,
                launch_acknowledged=trusted_host_confirmation,
                custom_needs=request.custom_needs,
            )
        else:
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
            main_harness_sid = str(uuid.uuid4())
            mem_baseline, mem_obj = self._create_initial_memory(
                session=session,
                objective=request.prompt or f"{profile.display_name} interactive session",
                first_profile_name=profile.display_name,
                first_pane=MAIN_PANE,
                harness_session_id=main_harness_sid,
                evidence=evidence,
            )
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
            memory=mem_obj,
            memory_baseline=mem_baseline,
            current_tree=mem_baseline,
            harness_session_ids={MAIN_PANE: main_harness_sid},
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
            harness_sid = str(uuid.uuid4())
            runtime.panes[pane_id] = _Pane(pane_id, profile.id, profile.display_name, process)
            runtime.harness_session_ids[pane_id] = harness_sid
        runtime.evidence.record_event(
            "agent_joined",
            {"pane": pane_id, "profile_id": str(profile.id), "name": profile.display_name,
             "process_id": process.process_id, "harness_session_id": harness_sid},
        )
        self._sync_live_merkle_memory(runtime, force=True)
        return LaunchSessionResult(status="running", session=runtime.session, decision=decision, pane=pane_id)

    def close_agent(self, session_id: UUID, pane: str) -> None:
        if pane == MAIN_PANE:
            raise ValueError("stop the session to end its first agent")
        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
            if runtime is not None:
                runtime.closed_panes.add(pane)
        self._terminal_runtime(session_id, pane).cancel()

    def close_stage(self, session_id: UUID, pane: str) -> None:
        """Close any active stage/pane (including pane '0') without discarding history."""
        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
            if runtime is None:
                raise ValueError("terminal session is not running")
            if pane != MAIN_PANE and pane not in runtime.panes:
                raise ValueError("agent pane not found")
            runtime.closed_panes.add(pane)
            proc = runtime.process if pane == MAIN_PANE else runtime.panes[pane].process
        if runtime.evidence is not None:
            runtime.evidence.record_event(
                "stage_closed_by_operator",
                {"pane": pane, "harness_session_id": runtime.harness_session_ids.get(pane)},
            )
        proc.cancel()

    def _sync_live_merkle_memory(
        self,
        runtime: "_RuntimeSession",
        *,
        force: bool = False,
        min_interval_seconds: float = 1.5,
    ) -> str | None:
        """Keep the shared Merkle tree and .odessus/session_memory.json live across all terminals."""
        now = time.monotonic()
        with runtime.stage_lock:
            if runtime.current_tree is None or runtime.memory is None:
                return None
            if not force and (now - runtime.last_merkle_sync_at) < min_interval_seconds:
                return runtime.current_tree.root_hash
            runtime.last_merkle_sync_at = now
            try:
                if not runtime.session.workspace.is_dir():
                    return runtime.current_tree.root_hash
                new_tree, _ = runtime.current_tree.update(
                    runtime.session.workspace,
                    exclude_secrets=True,
                )
                changed = new_tree.root_hash != runtime.current_tree.root_hash
                runtime.current_tree = new_tree
                runtime.memory.merkle_root = new_tree.root_hash
                if runtime.memory_baseline is not None:
                    runtime.memory.update_cumulative_diff_from_trees(
                        runtime.memory_baseline, new_tree
                    )
                if changed or force:
                    save_tree_snapshot(runtime.session.workspace, new_tree)
                    runtime.memory.save(runtime.session.workspace)
                    if runtime.evidence is not None:
                        runtime.evidence.write_json(
                            "session_memory.json", runtime.memory.to_dict()
                        )
                        runtime.evidence.write_json(
                            "changes.json", runtime.memory.cumulative_diff
                        )
                return new_tree.root_hash
            except Exception:
                return runtime.current_tree.root_hash

    def get_session_memory(self, session_id: UUID) -> dict[str, object] | None:
        """Return live unified session memory or archived evidence/session_memory.json."""
        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
        if runtime is not None and runtime.memory is not None:
            self._sync_live_merkle_memory(runtime)
            with runtime.stage_lock:
                return runtime.memory.to_dict()
        session = next((item for item in self.list_sessions() if item.id == session_id), None)
        if session is None:
            raise ValueError("managed session not found")
        path = session.evidence_directory / "session_memory.json"
        if not path.is_file():
            return None
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            return loaded if isinstance(loaded, dict) else None
        except (OSError, ValueError):
            return None

    def session_panes(self, session_id: UUID) -> list[dict[str, object]]:
        """Every agent/stage in a session with herdr status and harness session id."""
        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
            extras = list(runtime.panes.values()) if runtime is not None else []
        if runtime is not None:
            merkle_root = self._sync_live_merkle_memory(runtime) or (
                runtime.current_tree.root_hash if runtime.current_tree else None
            )
            if runtime.pipeline_stages:
                recorded_panes = {str(item["pane"]): dict(item) for item in runtime.stage_history_panes}
                panes: list[dict[str, object]] = []
                for idx, stage in enumerate(runtime.pipeline_stages):
                    p_id = str(idx)
                    if p_id in recorded_panes:
                        panes.append(recorded_panes[p_id])
                    elif idx == runtime.current_stage_index:
                        proc = runtime.process if idx == 0 else (runtime.panes[p_id].process if p_id in runtime.panes else None)
                        status = (
                            proc.activity()
                            if isinstance(proc, PtyHostProcess)
                            else ("queued" if proc is None or isinstance(proc, _NoopProcess) else "working")
                        )
                        panes.append({
                            "pane": p_id,
                            "profile_id": str(stage.profile_id),
                            "name": stage.name or f"stage-{idx}",
                            "status": status,
                            "exit_code": getattr(proc, "exit_code", None),
                            "harness_session_id": runtime.harness_session_ids.get(p_id),
                            "stage_index": idx,
                            "closed": p_id in runtime.closed_panes,
                            "merkle_root": merkle_root,
                        })
                    else:
                        panes.append({
                            "pane": p_id,
                            "profile_id": str(stage.profile_id),
                            "name": stage.name or f"stage-{idx}",
                            "status": "queued",
                            "exit_code": None,
                            "harness_session_id": runtime.harness_session_ids.get(p_id),
                            "stage_index": idx,
                            "closed": False,
                            "merkle_root": merkle_root,
                        })
                return panes
            if isinstance(runtime.process, PtyHostProcess):
                panes = [{
                    "pane": MAIN_PANE,
                    "profile_id": str(runtime.session.profile_id),
                    "name": runtime.main_name,
                    "status": "done" if MAIN_PANE in runtime.closed_panes else runtime.process.activity(),
                    "exit_code": runtime.process.exit_code,
                    "harness_session_id": runtime.harness_session_ids.get(MAIN_PANE),
                    "stage_index": 0,
                    "closed": MAIN_PANE in runtime.closed_panes,
                    "merkle_root": merkle_root,
                }]
                panes += [{
                    "pane": pane.pane_id,
                    "profile_id": str(pane.profile_id),
                    "name": pane.name,
                    "status": "done" if pane.pane_id in runtime.closed_panes else pane.process.activity(),
                    "exit_code": pane.process.exit_code,
                    "harness_session_id": runtime.harness_session_ids.get(pane.pane_id),
                    "stage_index": int(pane.pane_id) if pane.pane_id.isdigit() else 0,
                    "closed": pane.pane_id in runtime.closed_panes,
                    "merkle_root": merkle_root,
                } for pane in extras]
                return panes
        session = next((item for item in self.list_sessions() if item.id == session_id), None)
        if session is None:
            raise ValueError("managed session not found")
        if (
            not (session.evidence_directory / "terminal.json").exists()
            and not (session.evidence_directory / "panes.json").exists()
        ):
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
        main_record = next(
            (r for r in runtime.memory.stage_history if r.pane_id == MAIN_PANE),
            None,
        ) if runtime.memory else None
        summary: list[dict[str, object]] = [{
            "pane": MAIN_PANE,
            "profile_id": str(runtime.session.profile_id),
            "name": runtime.main_name,
            "stage_index": 0,
            "harness_session_id": runtime.harness_session_ids.get(MAIN_PANE),
            "exit_code": main_record.exit_code if main_record else getattr(runtime.process, "exit_code", None),
            "merkle_root": main_record.root_after if main_record else None,
            "closed": MAIN_PANE in runtime.closed_panes,
        }]
        for idx, pane in enumerate(panes, start=1):
            result = pane.process.wait(timeout_seconds=runtime.timeout_seconds)
            evidence.write_text_file(f"terminal-{pane.pane_id}.txt", result.stdout)
            stage_rec = self._checkpoint_stage(
                runtime,
                stage_index=int(pane.pane_id) if pane.pane_id.isdigit() else idx,
                pane_id=pane.pane_id,
                profile_name=pane.name,
                harness_session_id=runtime.harness_session_ids.get(pane.pane_id, ""),
                exit_code=result.exit_code,
                status=result.status,
                error_excerpt=result.stderr or result.reason or "",
            )
            evidence.record_event(
                "agent_exited",
                {"pane": pane.pane_id, "status": result.status, "exit_code": result.exit_code,
                 "bytes_written": pane.process.input_bytes,
                 "harness_session_id": runtime.harness_session_ids.get(pane.pane_id)},
            )
            summary.append({
                "pane": pane.pane_id,
                "profile_id": str(pane.profile_id),
                "name": pane.name,
                "stage_index": stage_rec.index if stage_rec else idx,
                "harness_session_id": runtime.harness_session_ids.get(pane.pane_id),
                "exit_code": result.exit_code,
                "merkle_root": stage_rec.root_after if stage_rec else None,
                "closed": pane.pane_id in runtime.closed_panes,
            })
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
        if runtime is not None and (isinstance(runtime.process, PtyHostProcess) or runtime.pipeline_stages):
            process = runtime.process if pane == MAIN_PANE else (
                runtime.panes[pane].process if pane in runtime.panes else None
            )
            if isinstance(process, PtyHostProcess) and pane not in runtime.closed_panes:
                page = process.read_output(stdout_offset=offset, stderr_offset=0, max_bytes=max_bytes)
                return page.stdout, page.stdout_cursor, process.exited
            # Replay an already-finished or closed pipeline/agent pane while others continue.
            if pane != MAIN_PANE and not pane.isdigit():
                raise ValueError("agent pane not found")
            ev_dir = runtime.session.evidence_directory
            for candidate in (f"terminal-{pane}.txt", "stdout.txt" if pane == MAIN_PANE else ""):
                if candidate and (ev_dir / candidate).is_file():
                    transcript = (ev_dir / candidate).read_bytes()
                    chunk = transcript[offset : offset + max_bytes]
                    return chunk, offset + len(chunk), offset + len(chunk) >= len(transcript)
            if runtime.pipeline_stages and pane.isdigit() and int(pane) < len(runtime.pipeline_stages):
                return b"", 0, False
            if process is None:
                raise ValueError("agent pane not found")
            page = process.read_output(stdout_offset=offset, stderr_offset=0, max_bytes=max_bytes)
            return page.stdout, page.stdout_cursor, getattr(process, "exited", False)

        session = next((item for item in self.list_sessions() if item.id == session_id), None)
        if session is None:
            raise ValueError("managed session not found")
        if (
            not (session.evidence_directory / "terminal.json").exists()
            and not (session.evidence_directory / "panes.json").exists()
        ):
            raise ValueError("session is not a terminal session")
        try:
            if pane != MAIN_PANE and not pane.isdigit():
                raise ValueError("agent pane not found")
            transcript = b""
            for candidate in (f"terminal-{pane}.txt", "stdout.txt" if pane == MAIN_PANE else ""):
                if candidate and (session.evidence_directory / candidate).is_file():
                    transcript = (session.evidence_directory / candidate).read_bytes()
                    break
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
                if runtime.isolation_kind == "docker_sandbox":
                    remove_session_sandboxes(runtime.session.id.hex)
                else:
                    self._remove_labelled_docker_objects(runtime.session.id.hex)
            runtime.completed.wait(timeout=min(runtime.timeout_seconds, 2.0))
        return replace(
            session,
            state=ManagedSessionState.CANCELLED,
            process_id=None,
        )

    def delete_session(self, session_id: UUID) -> ManagedSession:
        with self._runtime_lock:
            runtime = self._runtime_sessions.get(session_id)
        if runtime is not None:
            with self._runtime_lock:
                runtime.closing = True
                panes = list(runtime.panes.values())
            for pane in panes:
                pane.process.cancel()
            runtime.process.cancel()
            if runtime.isolated:
                if runtime.isolation_kind == "docker_sandbox":
                    remove_session_sandboxes(runtime.session.id.hex)
                else:
                    self._remove_labelled_docker_objects(runtime.session.id.hex)
            runtime.completed.wait(timeout=min(runtime.timeout_seconds, 2.0))
            with self._runtime_lock:
                self._runtime_sessions.pop(session_id, None)

        deleted = self._store.delete_managed_session(session_id)
        if not deleted.available:
            raise ControlPlaneUnavailable(deleted.reason or "control store unavailable")
        if deleted.reason or deleted.session is None:
            raise ValueError(deleted.reason or "managed session not found")

        session_dir = deleted.session.evidence_directory.parent.resolve()
        if session_dir.parent == self._sessions_root:
            shutil.rmtree(session_dir, ignore_errors=True)
        return deleted.session

    # MARK: unified session memory & consecutive pipelines

    def _create_initial_memory(
        self,
        *,
        session: ManagedSession,
        objective: str,
        first_profile_name: str,
        first_pane: str,
        harness_session_id: str,
        evidence: EvidenceWriter | None,
    ) -> tuple[MerkleTree | None, SessionMemory | None]:
        try:
            baseline = MerkleTree.build(session.workspace, exclude_secrets=True)
            save_tree_snapshot(session.workspace, baseline)
            memory = SessionMemory(
                session_id=str(session.id),
                project=session.repository.name or "Odessus",
                objective=objective,
                merkle_root=baseline.root_hash,
                active_stage={
                    "index": 0,
                    "pane": first_pane,
                    "profile_name": first_profile_name,
                    "harness_session_id": harness_session_id,
                    "status": "running",
                },
            )
            memory.save(session.workspace)
            install_workspace_harness_skill(session.workspace)
            if evidence is not None:
                evidence.write_json("session_memory.json", memory.to_dict())
                evidence.write_json("changes.json", memory.cumulative_diff)
            return baseline, memory
        except Exception as error:
            if evidence is not None:
                evidence.record_event(
                    "evidence_degraded",
                    {"stage": "session_memory_init", "error": type(error).__name__},
                )
            return None, None

    def _checkpoint_stage(
        self,
        runtime: "_RuntimeSession",
        *,
        stage_index: int,
        pane_id: str,
        profile_name: str,
        harness_session_id: str,
        exit_code: int | None,
        status: str,
        error_excerpt: str = "",
    ) -> StageRecord | None:
        with runtime.stage_lock:
            if runtime.memory is None or runtime.current_tree is None:
                return None
            try:
                if not runtime.session.workspace.is_dir():
                    return None
                prev_tree = runtime.current_tree
                new_tree, stage_diff = prev_tree.update(
                    runtime.session.workspace,
                    exclude_secrets=True,
                )
                save_tree_snapshot(runtime.session.workspace, new_tree)
                root_before = prev_tree.root_hash
                root_after = new_tree.root_hash
                runtime.current_tree = new_tree

                modified_paths = tuple(
                    sorted(
                        set(stage_diff.added)
                        | set(stage_diff.modified)
                        | set(stage_diff.removed)
                    )
                )
                record = StageRecord(
                    index=stage_index,
                    profile_name=profile_name,
                    status=status,
                    exit_code=exit_code if exit_code is not None else -1,
                    root_before=root_before,
                    root_after=root_after,
                    modified_paths=modified_paths,
                    harness_session_id=harness_session_id,
                    pane_id=pane_id,
                )
                runtime.memory.record_stage_completion(record, root_after, stage_diff)
                if runtime.memory_baseline is not None:
                    runtime.memory.update_cumulative_diff_from_trees(
                        runtime.memory_baseline, new_tree
                    )

                has_error = (exit_code is not None and exit_code != 0) or (
                    status not in {"completed", "succeeded"}
                )
                if has_error:
                    culprit_paths = (
                        modified_paths
                        or tuple(runtime.memory.cumulative_diff.get("modified", []))
                        or tuple(runtime.memory.cumulative_diff.get("added", []))
                    )
                    culprit_chunks = (
                        new_tree.trace_error(culprit_paths) if culprit_paths else ()
                    )
                    runtime.memory.record_error(
                        ErrorRecord(
                            failed_stage=stage_index,
                            culprit_paths=culprit_paths,
                            culprit_chunks=culprit_chunks,
                            error_excerpt=(error_excerpt or f"stage {stage_index} {status}")[-500:],
                            exit_code=exit_code if exit_code is not None else 1,
                        )
                    )
                elif runtime.memory.error_provenance.has_error:
                    runtime.memory.clear_error()

                runtime.memory.save(runtime.session.workspace)
                if runtime.evidence is not None:
                    runtime.evidence.write_json(
                        "session_memory.json", runtime.memory.to_dict()
                    )
                    runtime.evidence.write_json(
                        "changes.json", runtime.memory.cumulative_diff
                    )
                    runtime.evidence.record_event(
                        "merkle_checkpoint",
                        {
                            "stage_index": stage_index,
                            "pane": pane_id,
                            "harness_session_id": harness_session_id,
                            "root_before": root_before,
                            "root_after": root_after,
                            "added_count": len(stage_diff.added),
                            "modified_count": len(stage_diff.modified),
                            "removed_count": len(stage_diff.removed),
                            "has_error": runtime.memory.error_provenance.has_error,
                        },
                    )
                return record
            except Exception as error:
                if runtime.evidence is not None:
                    runtime.evidence.record_event(
                        "evidence_degraded",
                        {"stage": "merkle_checkpoint", "error": type(error).__name__},
                    )
                return None

    def launch_pipeline(
        self,
        repository: Path,
        stages: Sequence[StageSpec],
        *,
        objective: str,
        trusted_host_confirmation: bool,
        interactive: bool = False,
        cols: int = 120,
        rows: int = 32,
        timeout_seconds: float = 1800.0,
        custom_needs: CustomPolicyNeeds | None = None,
    ) -> LaunchSessionResult:
        """Run multiple harnesses strictly consecutively inside one singular session."""
        repo = repository.expanduser().resolve()
        if not repo.is_dir():
            raise ValueError("repository must be an existing directory")
        if not stages or len(stages) > MAX_PANES:
            raise ValueError(f"stages must contain between 1 and {MAX_PANES} stages")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if custom_needs is not None:
            custom_needs.validate()

        stage_profiles: list[AgentCliProfile] = []
        last_decision: PolicyDecision | None = None
        for spec in stages:
            profile_result = self._store.get_agent_profile(spec.profile_id)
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
            decision = decide_with_preset(
                ExecutionPreset.STAGE_PIPELINE,
                TaskRequirements(network=NetworkAccess.HOST_DEFAULT, agent_cli=True),
                agent_profile=profile_result.profile,
                launch_acknowledged=trusted_host_confirmation,
                custom_needs=custom_needs,
            )
            last_decision = decision
            if decision.selected_backend.value != "trusted_host":
                return LaunchSessionResult(
                    status="blocked",
                    decision=decision,
                    reason="; ".join(decision.reasons),
                )
            stage_profiles.append(profile_result.profile)

        session_id = uuid.uuid4()
        session_directory = self._sessions_root / str(session_id)
        session = ManagedSession(
            id=session_id,
            profile_id=stage_profiles[0].id,
            repository=repo,
            workspace=session_directory / "workspace",
            prompt_digest=hashlib.sha256(objective.encode("utf-8")).hexdigest(),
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
                decision=last_decision,
                reason=reserved.reason or "control store unavailable",
            )
        if reserved.session is None:
            return LaunchSessionResult(
                status="blocked",
                decision=last_decision,
                reason=reserved.reason or "session reservation refused",
            )

        try:
            self._sessions_root.mkdir(parents=True, mode=0o700, exist_ok=True)
            snapshot = create_workspace(repo, sessions_root=self._sessions_root)
            snapshot.workspace_root.parent.rename(session_directory)
            evidence = EvidenceWriter(session.evidence_directory)
            evidence.record_event(
                "pipeline_launch_requested",
                {
                    "session_id": str(session.id),
                    "stage_count": len(stages),
                    "harnesses": [p.display_name for p in stage_profiles],
                    "prompt_digest": session.prompt_digest,
                },
            )
            if last_decision is not None:
                evidence.write_json("decision.json", last_decision)
            if interactive or any(s.interactive for s in stages):
                evidence.write_json(
                    "terminal.json",
                    {"interactive": True, "cols": cols, "rows": rows},
                )
            baseline = self._record_baseline(repo, evidence, self._sessions_root)
            first_harness_sid = str(uuid.uuid4())
            mem_baseline, mem_obj = self._create_initial_memory(
                session=session,
                objective=objective,
                first_profile_name=stages[0].name or stage_profiles[0].display_name,
                first_pane=MAIN_PANE,
                harness_session_id=first_harness_sid,
                evidence=evidence,
            )
        except Exception:
            self._finish_failed_launch(session)
            return LaunchSessionResult(
                status="failed",
                session=session,
                decision=last_decision,
                reason="pipeline workspace setup failed",
            )

        # Reserve running state with controller PID until stage 0 process spawns.
        started = self._store.mark_managed_session_running(
            session.id,
            process_id=os.getpid(),
        )
        if not started.available or started.reason:
            self._finish_failed_launch(session)
            return LaunchSessionResult(
                status="unavailable" if not started.available else "failed",
                session=session,
                decision=last_decision,
                reason=started.reason or "control store unavailable after start",
            )

        running_session = replace(
            session,
            state=ManagedSessionState.RUNNING,
            process_id=os.getpid(),
        )
        noop_proc = _NoopProcess()
        normalized_stages = [
            StageSpec(
                profile_id=s.profile_id,
                prompt=s.prompt,
                interactive=s.interactive or interactive,
                name=s.name or p.display_name,
            )
            for s, p in zip(stages, stage_profiles)
        ]
        runtime = _RuntimeSession(
            session=running_session,
            process=noop_proc,
            evidence=evidence,
            source_hash=snapshot.source_hash,
            sessions_root=self._sessions_root,
            timeout_seconds=timeout_seconds,
            completed=threading.Event(),
            baseline=baseline,
            main_name=stage_profiles[0].display_name,
            memory=mem_obj,
            memory_baseline=mem_baseline,
            current_tree=mem_baseline,
            harness_session_ids={MAIN_PANE: first_harness_sid},
            pipeline_stages=normalized_stages,
            pipeline_interactive=interactive,
            pipeline_cols=cols,
            pipeline_rows=rows,
            pipeline_objective=objective,
        )
        with self._runtime_lock:
            self._runtime_sessions[session.id] = runtime
        threading.Thread(
            target=self._run_pipeline,
            args=(runtime, stage_profiles),
            name=f"odessus-pipeline-{session.id}",
            daemon=True,
        ).start()
        return LaunchSessionResult(
            status="running",
            session=running_session,
            decision=last_decision,
        )

    def _run_pipeline(
        self,
        runtime: "_RuntimeSession",
        stage_profiles: list[AgentCliProfile],
    ) -> None:
        state = ManagedSessionState.FAILED
        original_unchanged = False
        evidence = runtime.evidence
        assert evidence is not None
        all_stdout: list[str] = []
        all_stderr: list[str] = []
        final_result: HostProcessResult | None = None

        try:
            for idx, (spec, profile) in enumerate(
                zip(runtime.pipeline_stages, stage_profiles)
            ):
                if runtime.closing:
                    break
                pane_id = str(idx)
                harness_sid = runtime.harness_session_ids.get(pane_id) or str(uuid.uuid4())
                runtime.harness_session_ids[pane_id] = harness_sid
                stage_name = spec.name or profile.display_name
                stage_prompt = (
                    spec.prompt
                    if spec.interactive
                    else (
                        spec.prompt.strip()
                        or f"Continue session objective from .odessus/session_memory.json: {runtime.pipeline_objective}"
                    )
                )

                with runtime.stage_lock:
                    if runtime.closing:
                        break
                    if pane_id in runtime.closed_panes:
                        continue
                    runtime.current_stage_index = idx
                    if runtime.memory is not None and runtime.session.workspace.is_dir():
                        runtime.memory.active_stage = {
                            "index": idx,
                            "pane": pane_id,
                            "profile_name": stage_name,
                            "harness_session_id": harness_sid,
                            "status": "running",
                        }
                        runtime.memory.save(runtime.session.workspace)
                        evidence.write_json(
                            "session_memory.json", runtime.memory.to_dict()
                        )

                    if spec.interactive:
                        argv = self._profiles.render_interactive_argv(
                            profile, prompt=stage_prompt
                        )
                        process: _RunningProcess = PtyHostProcess(
                            argv,
                            cwd=runtime.session.workspace,
                            env=trusted_host_environment(os.environ),
                            cols=runtime.pipeline_cols,
                            rows=runtime.pipeline_rows,
                        )
                    else:
                        argv = self._profiles.render_launch_argv(
                            profile,
                            prompt=stage_prompt,
                            workspace=runtime.session.workspace,
                            stream=False,
                        )
                        process = self._supervisor.start(
                            argv,
                            cwd=runtime.session.workspace,
                            env=None,
                        )
                    if idx == 0:
                        runtime.process = process
                    else:
                        runtime.panes[pane_id] = _Pane(
                            pane_id,
                            profile.id,
                            stage_name,
                            process,  # type: ignore[arg-type]
                        )

                evidence.record_event(
                    "stage_started",
                    {
                        "stage_index": idx,
                        "pane": pane_id,
                        "profile_id": str(profile.id),
                        "name": stage_name,
                        "harness_session_id": harness_sid,
                        "merkle_root_before": (
                            runtime.current_tree.root_hash
                            if runtime.current_tree
                            else None
                        ),
                    },
                )

                result = process.wait(timeout_seconds=runtime.timeout_seconds)
                final_result = result
                evidence.write_text_file(f"terminal-{pane_id}.txt", result.stdout)
                if result.stdout:
                    all_stdout.append(f"[{stage_name} stage {idx}]\n{result.stdout}")
                if result.stderr:
                    all_stderr.append(f"[{stage_name} stage {idx}]\n{result.stderr}")

                stage_rec = self._checkpoint_stage(
                    runtime,
                    stage_index=idx,
                    pane_id=pane_id,
                    profile_name=stage_name,
                    harness_session_id=harness_sid,
                    exit_code=result.exit_code,
                    status=result.status,
                    error_excerpt=result.stderr or result.reason or "",
                )
                with runtime.stage_lock:
                    runtime.closed_panes.add(pane_id)
                    runtime.stage_history_panes.append({
                        "pane": pane_id,
                        "profile_id": str(profile.id),
                        "name": stage_name,
                        "stage_index": idx,
                        "harness_session_id": harness_sid,
                        "status": "done",
                        "exit_code": result.exit_code,
                        "merkle_root_before": stage_rec.root_before if stage_rec else None,
                        "merkle_root_after": stage_rec.root_after if stage_rec else None,
                        "merkle_root": stage_rec.root_after if stage_rec else None,
                        "closed": True,
                    })
                evidence.record_event(
                    "stage_completed",
                    {
                        "stage_index": idx,
                        "pane": pane_id,
                        "harness_session_id": harness_sid,
                        "status": result.status,
                        "exit_code": result.exit_code,
                        "merkle_root_after": stage_rec.root_after if stage_rec else None,
                    },
                )

            evidence.write_text_file("stdout.txt", "\n".join(all_stdout))
            evidence.write_text_file("stderr.txt", "\n".join(all_stderr))
            evidence.write_json("panes.json", runtime.stage_history_panes)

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

            if (
                not runtime.closing
                and final_result is not None
                and final_result.status == "completed"
                and (final_result.exit_code in (None, 0))
                and len(runtime.stage_history_panes) == len(runtime.pipeline_stages)
                and original_unchanged
            ):
                state = ManagedSessionState.COMPLETED

            evidence.record_event(
                "process_finished",
                {
                    "process_id": final_result.process_id if final_result else os.getpid(),
                    "status": "completed" if state == ManagedSessionState.COMPLETED else "failed",
                    "exit_code": final_result.exit_code if final_result else -1,
                    "original_unchanged": original_unchanged,
                },
            )
            evidence.write_json(
                "result.json",
                {
                    "status": "completed" if state == ManagedSessionState.COMPLETED else "failed",
                    "exit_code": final_result.exit_code if final_result else -1,
                    "reason": final_result.reason if final_result else None,
                    "output_truncated": False,
                    "stdout_base": 0,
                    "stderr_base": 0,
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
            task_file.unlink(missing_ok=True)
            self._store.finish_managed_session(session_id, state=ManagedSessionState.FAILED)
            return LaunchSessionResult(status="failed", session=session,
                                       reason=started.reason or "control store unavailable after start")
        running = replace(session, state=ManagedSessionState.RUNNING, process_id=process.process_id)
        runtime = _RuntimeSession(
            session=running, process=process, evidence=None, source_hash="",
            sessions_root=self._sessions_root, timeout_seconds=timeout + 120,
            completed=threading.Event(), main_name=profile.display_name,
            isolated=True, task_file=task_file, isolation_kind="docker",
        )
        with self._runtime_lock:
            self._runtime_sessions[session_id] = runtime
        threading.Thread(target=self._complete_isolated, args=(runtime,),
                         name=f"odessus-isolated-{session_id}", daemon=True).start()
        return LaunchSessionResult(status="running", session=running)

    def _launch_docker_sandbox(
        self,
        request: LaunchRequest,
        profile: AgentCliProfile,
        repository: Path,
    ) -> LaunchSessionResult:
        if profile.readiness != AgentProfileReadiness.CONNECTED:
            return LaunchSessionResult(status="blocked", reason="agent profile is not connected")
        option = sbx_option(profile.display_name)
        if not option.available:
            reason = option.reason or "Docker Sandboxes (sbx) is unavailable"
            details = [reason]
            if option.fix:
                details.append(f"Fix: {option.fix}")
            if option.fallback_mode:
                details.append(f"Fallback available: {option.fallback_mode}")
            return LaunchSessionResult(status="blocked", reason=" · ".join(details))

        spec = AGENT_CONTAINERS.get(profile.display_name.lower())
        if spec is None:
            allow_hosts = AGENT_PROVIDER_HOSTS.get(
                profile.display_name.lower(),
                ("api.anthropic.com:443",),
            )
            if request.custom_needs and request.custom_needs.allow_hosts:
                allow_hosts = tuple(dict.fromkeys((*allow_hosts, *request.custom_needs.allow_hosts)))
            spec = AgentContainer(
                name=profile.display_name.lower(),
                image="sbx-shell",
                allow_hosts=allow_hosts,
                secret="",
                argv=tuple(
                    part if part != "{workspace}" else str(repository)
                    for part in profile.launch_argv_template
                ),
                build_hint="",
            )

        session_id = uuid.uuid4()
        session_directory = self._sessions_root / session_id.hex
        session = ManagedSession(
            id=session_id,
            profile_id=profile.id,
            repository=repository,
            workspace=session_directory / "workspace",
            prompt_digest=hashlib.sha256(request.prompt.encode("utf-8")).hexdigest(),
            execution_mode=ExecutionMode.ISOLATED,
            isolation_mode=IsolationMode.DOCKER_SANDBOX,
            evidence_directory=session_directory,
        )
        reserved = self._store.reserve_managed_session(
            session, max_active_sessions=self._max_active_sessions
        )
        if not reserved.available:
            return LaunchSessionResult(
                status="unavailable",
                reason=reserved.reason or "control store unavailable",
            )
        if reserved.session is None:
            return LaunchSessionResult(
                status="blocked",
                reason=reserved.reason or "session reservation refused",
            )

        self._sessions_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        task_file = self._sessions_root / f"{session_id.hex}.task.json"
        task_file.write_text(TASK_JSON, encoding="utf-8")
        extra_hosts = request.custom_needs.allow_hosts if request.custom_needs else ()
        argv = isolated_argv(
            python=sys.executable,
            spec=spec,
            repository=repository,
            prompt=request.prompt,
            task_file=task_file,
            sessions_root=self._sessions_root,
            session_hex=session_id.hex,
            image_reference=spec.image,
            extra_allow_hosts=extra_hosts,
            sbx_mode=request.sbx_mode,
            harness_name=profile.display_name,
        )
        timeout = min(max(request.timeout_seconds, 60.0), 600.0)
        try:
            process = self._supervisor.start(
                argv,
                cwd=self._sessions_root,
                env={
                    "ODESSUS_DOCKER_SANDBOX": "1",
                    "ODESSUS_DOCKER_TIMEOUT_SECONDS": str(int(timeout)),
                    "ODESSUS_DOCKER_MEMORY_MB": "1536",
                },
            )
        except Exception:
            task_file.unlink(missing_ok=True)
            self._store.finish_managed_session(session_id, state=ManagedSessionState.FAILED)
            return LaunchSessionResult(
                status="failed",
                session=session,
                reason="docker_sandbox launch failed",
            )

        started = self._store.mark_managed_session_running(
            session_id, process_id=process.process_id
        )
        if not started.available or started.reason:
            process.cancel()
            task_file.unlink(missing_ok=True)
            self._store.finish_managed_session(session_id, state=ManagedSessionState.FAILED)
            return LaunchSessionResult(
                status="failed",
                session=session,
                reason=started.reason or "control store unavailable after start",
            )
        running = replace(
            session, state=ManagedSessionState.RUNNING, process_id=process.process_id
        )
        runtime = _RuntimeSession(
            session=running,
            process=process,
            evidence=None,
            source_hash="",
            sessions_root=self._sessions_root,
            timeout_seconds=timeout + 120,
            completed=threading.Event(),
            main_name=profile.display_name,
            isolated=True,
            task_file=task_file,
            isolation_kind="docker_sandbox",
            sbx_mode=request.sbx_mode,
        )
        with self._runtime_lock:
            self._runtime_sessions[session_id] = runtime
        threading.Thread(
            target=self._complete_isolated,
            args=(runtime,),
            name=f"odessus-sbx-{session_id}",
            daemon=True,
        ).start()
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
            evidence.write_text_file("terminal-0.txt", result.stdout)
            self._checkpoint_stage(
                runtime,
                stage_index=0,
                pane_id=MAIN_PANE,
                profile_name=runtime.main_name,
                harness_session_id=runtime.harness_session_ids.get(MAIN_PANE, ""),
                exit_code=result.exit_code,
                status=result.status,
                error_excerpt=result.stderr or result.reason or "",
            )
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


class _NoopProcess:
    process_id: int = os.getpid()

    def read_output(
        self,
        *,
        stdout_offset: int,
        stderr_offset: int,
        max_bytes: int,
    ) -> HostProcessOutput:
        return HostProcessOutput(b"", b"", stdout_offset, stderr_offset, False)

    def wait(self, *, timeout_seconds: float) -> HostProcessResult:
        return HostProcessResult(self.process_id, "completed", 0, "", "", False, None)

    def cancel(self) -> bool:
        return True
