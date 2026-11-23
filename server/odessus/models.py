import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Mapping, Protocol
from uuid import UUID

if TYPE_CHECKING:
    from odessus.evidence import EvidenceWriter

class FileSystemAccess(StrEnum):
    READ_ONLY = "read_only"
    SCOPED_WRITE = "scoped_write"
    FULL_WORKSPACE="full_workspace"

class NetworkAccess(StrEnum):
    NONE = "none"
    ALLOWLISTED = "allowlisted"
    HOST_DEFAULT = "host_default"
    UNRESTRICTED = "unrestricted"


class ExecutionMode(StrEnum):
    ISOLATED = "isolated"
    TRUSTED_HOST = "trusted_host"


class IsolationMode(StrEnum):
    NONE = "none"
    WASMTIME = "wasmtime"
    DOCKER = "docker"
    DOCKER_SANDBOX = "docker_sandbox"
    FIRECRACKER = "firecracker"
    APPLE_VIRTUALIZATION = "apple_virtualization"
    HYPERV = "hyperv"
    WSL2 = "wsl2"
    TRUSTED_HOST = "trusted_host"


class Sensitivity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

class EstimatedRuntime(StrEnum):
    SHORT = "short"
    MEDIUM = "medium"
    LONG = "long"


class AgentProfileReadiness(StrEnum):
    DETECTED = "detected"
    EXECUTABLE_READY = "executable_ready"
    CONNECTED = "connected"
    UNAVAILABLE = "unavailable"


class Capability(StrEnum):
    WORKSPACE_WRITE = "workspace_write"
    PACKAGE_INSTALL = "package_install"
    NETWORK = "network"
    SECRET = "secret"
    SUBPROCESS = "subprocess"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"


class ManagedSessionState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    APPROVAL_PENDING = "approval_pending"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


_SESSION_TRANSITIONS: Mapping[ManagedSessionState, frozenset[ManagedSessionState]] = {
    ManagedSessionState.QUEUED: frozenset({
        ManagedSessionState.RUNNING,
        ManagedSessionState.CANCELLED,
        ManagedSessionState.EXPIRED,
    }),
    ManagedSessionState.RUNNING: frozenset({
        ManagedSessionState.APPROVAL_PENDING,
        ManagedSessionState.COMPLETED,
        ManagedSessionState.FAILED,
        ManagedSessionState.CANCELLED,
        ManagedSessionState.EXPIRED,
    }),
    ManagedSessionState.APPROVAL_PENDING: frozenset({
        ManagedSessionState.RUNNING,
        ManagedSessionState.CANCELLED,
        ManagedSessionState.EXPIRED,
    }),
    ManagedSessionState.COMPLETED: frozenset(),
    ManagedSessionState.FAILED: frozenset(),
    ManagedSessionState.CANCELLED: frozenset(),
    ManagedSessionState.EXPIRED: frozenset(),
}


def transition_session_state(
    current: ManagedSessionState,
    target: ManagedSessionState,
) -> ManagedSessionState:
    if target not in _SESSION_TRANSITIONS[current]:
        raise ValueError(f"invalid session transition: {current} -> {target}")
    return target


class ExecutionTier(StrEnum):
    TIER0 = "tier0"
    TIER1 = "tier1"
    TIER2 = "tier2"
    TRUSTED_HOST = "trusted_host"
    BLOCKED = "blocked"


class BackendKind(StrEnum):
    HOST = "host"
    WASMTIME = "wasmtime"
    FIRECRACKER = "firecracker"
    APPLE_VIRTUALIZATION = "apple_virtualization"
    HYPERV = "hyperv"
    WSL2 = "wsl2"
    DOCKER = "docker"
    DOCKER_SANDBOX = "docker_sandbox"
    TRUSTED_HOST = "trusted_host"
    NONE = "none"
 
 
@dataclass(frozen=True, slots=True)
class PolicyDecision:
    selected_tier: ExecutionTier
    selected_backend: BackendKind
    execution_mode: ExecutionMode = ExecutionMode.ISOLATED
    isolation_mode: IsolationMode = IsolationMode.NONE
    reasons: tuple[str, ...] = ()
    denied_capabilities: tuple[str, ...] = ()
    approval_required: bool = False
    
@dataclass(frozen=True, slots=True)
class TaskRequirements:
    filesystem: FileSystemAccess = FileSystemAccess.READ_ONLY
    network: NetworkAccess = NetworkAccess.NONE
    sensitivity: Sensitivity = Sensitivity.LOW
    native_processes: bool = False
    compiler: bool = False
    shell: bool = False
    agent_cli: bool = False
    max_duration_seconds: int = 30
    max_memory_mb: int = 256
    package_install: bool = False
    
    def validate(self) -> None:
        if self.max_duration_seconds <= 0:
            raise ValueError("max_duration_seconds must be positive")
        if self.max_memory_mb <= 0:
            raise ValueError("max_memory_mb must be positive")


@dataclass(frozen=True, slots=True)    
class RepositoryProfile:
    languages: tuple[str, ...] = ()
    package_manager: str | None = None
    test_runner: str | None = None
    native_dependencies: bool = False
    docker_files: bool = False
    lockfiles: tuple[str, ...] = ()
    repository_size_bytes: int = 0
    estimated_runtime: EstimatedRuntime = EstimatedRuntime.SHORT
    

    def validate(self) -> None:
        if self.repository_size_bytes < 0:
            raise ValueError(
                "repository_size_bytes cannot be negative"
         )


@dataclass(frozen=True, slots=True)
class AgentCliProfile:
    """An operator-selected local agent CLI; never contains credentials."""

    id: UUID
    display_name: str
    executable: Path
    version_argv: tuple[str, ...]
    launch_argv_template: tuple[str, ...]
    readiness: AgentProfileReadiness = AgentProfileReadiness.DETECTED

    def validate(self) -> None:
        if not self.display_name.strip():
            raise ValueError("display_name must not be blank")
        if not self.executable.is_absolute():
            raise ValueError("executable must be absolute")
        if not self.version_argv:
            raise ValueError("version_argv must not be empty")
        if not self.launch_argv_template:
            raise ValueError("launch_argv_template must not be empty")

        for argument in self.version_argv:
            self._validate_argument(argument)
            if "{" in argument or "}" in argument:
                raise ValueError("version_argv must not contain placeholders")

        for argument in self.launch_argv_template:
            self._validate_argument(argument)
            self._validate_launch_placeholders(argument)

    @staticmethod
    def _validate_argument(argument: str) -> None:
        if not isinstance(argument, str) or not argument:
            raise ValueError("argv entries must be non-empty strings")

    @staticmethod
    def _validate_launch_placeholders(argument: str) -> None:
        placeholders = re.findall(r"{([^{}]+)}", argument)
        if any(value not in {"prompt", "workspace"} for value in placeholders):
            raise ValueError("unsupported launch template placeholder")

        without_known_placeholders = argument.replace(
            "{prompt}", ""
        ).replace("{workspace}", "")
        if "{" in without_known_placeholders or "}" in without_known_placeholders:
            raise ValueError("invalid launch template placeholder")


@dataclass(frozen=True, slots=True)
class ManagedSession:
    id: UUID
    profile_id: UUID
    repository: Path
    workspace: Path
    prompt_digest: str
    execution_mode: ExecutionMode
    isolation_mode: IsolationMode
    evidence_directory: Path
    state: ManagedSessionState = ManagedSessionState.QUEUED
    process_id: int | None = None
    # When the control store created the record; display only.
    created_at: datetime | None = None

    def validate(self) -> None:
        for name, path in (
            ("repository", self.repository),
            ("workspace", self.workspace),
            ("evidence_directory", self.evidence_directory),
        ):
            if not path.is_absolute():
                raise ValueError(f"{name} must be absolute")
        if not re.fullmatch(r"[0-9a-f]{64}", self.prompt_digest):
            raise ValueError("prompt_digest must be a sha256 hex digest")
        if self.execution_mode == ExecutionMode.TRUSTED_HOST:
            if self.isolation_mode != IsolationMode.TRUSTED_HOST:
                raise ValueError("trusted_host execution requires trusted_host isolation")
        elif self.isolation_mode == IsolationMode.TRUSTED_HOST:
            raise ValueError("trusted_host isolation requires trusted_host execution")
        if self.process_id is not None and self.process_id <= 0:
            raise ValueError("process_id must be positive")


@dataclass(frozen=True, slots=True)
class OutputCursor:
    """Byte offsets for independently captured stdout and stderr streams."""

    stdout: int = 0
    stderr: int = 0

    def validate(self) -> None:
        if (
            not isinstance(self.stdout, int)
            or isinstance(self.stdout, bool)
            or self.stdout < 0
        ):
            raise ValueError("stdout cursor must be a non-negative integer")
        if (
            not isinstance(self.stderr, int)
            or isinstance(self.stderr, bool)
            or self.stderr < 0
        ):
            raise ValueError("stderr cursor must be a non-negative integer")


@dataclass(frozen=True, slots=True)
class OutputPage:
    """A bounded, cursor-addressed page of managed-session process output."""

    session_id: UUID
    stdout: str
    stderr: str
    cursor: OutputCursor
    complete: bool
    output_truncated: bool

    def validate(self) -> None:
        self.cursor.validate()
        if not isinstance(self.stdout, str) or not isinstance(self.stderr, str):
            raise ValueError("output streams must be strings")
        if not isinstance(self.complete, bool):
            raise ValueError("complete must be boolean")
        if not isinstance(self.output_truncated, bool):
            raise ValueError("output_truncated must be boolean")


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    id: UUID
    session_id: UUID
    capability: Capability
    scope: Mapping[str, object]
    justification: str
    requested_at: datetime
    expires_at: datetime
    status: ApprovalStatus = ApprovalStatus.PENDING

    def validate(self) -> None:
        _validate_scope(self.scope)
        _validate_timestamp(self.requested_at, "requested_at")
        _validate_timestamp(self.expires_at, "expires_at")
        if not self.justification.strip() or len(self.justification) > 1_000:
            raise ValueError("justification must contain at most 1000 characters")
        if self.expires_at <= self.requested_at:
            raise ValueError("expires_at must be after requested_at")
        if self.expires_at - self.requested_at > timedelta(minutes=5):
            raise ValueError("approval expiry must not exceed five minutes")

    def is_expired(self, now: datetime) -> bool:
        _validate_timestamp(now, "now")
        return now >= self.expires_at


@dataclass(frozen=True, slots=True)
class ApprovalGrant:
    id: UUID
    request_id: UUID
    session_id: UUID
    scope: Mapping[str, object]
    expires_at: datetime
    decision_at: datetime
    approved_by: str = "local_operator"
    one_use: bool = True

    def validate(self) -> None:
        _validate_scope(self.scope)
        _validate_timestamp(self.expires_at, "expires_at")
        _validate_timestamp(self.decision_at, "decision_at")
        if self.approved_by != "local_operator":
            raise ValueError("approved_by must be local_operator")
        if not self.one_use:
            raise ValueError("approval grants must be one-use")
        if self.expires_at <= self.decision_at:
            raise ValueError("grant expires before it can be used")


def _validate_scope(scope: Mapping[str, object]) -> None:
    if not isinstance(scope, Mapping) or not scope:
        raise ValueError("scope must be a non-empty object")


def _validate_timestamp(timestamp: datetime, name: str) -> None:
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


class OperationKind(StrEnum):
    INSPECT_FILE = "inspect_file"
    RUN_COMMAND = "run_command"


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    operation: OperationKind
    relative_path: str
    argv: tuple[str, ...] = ()
    artifact_paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CapabilityReport:
    """Advisory result of ``Executor.can_run``; never selects a backend."""

    supported: bool
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    status: str  # "succeeded" | "failed" | "blocked"
    value: int | str | None = None
    error: str | None = None


class Executor(Protocol):
    def can_run(self, request: ExecutionRequest) -> CapabilityReport: ...

    def execute(
        self,
        request: ExecutionRequest,
        evidence: "EvidenceWriter | None" = None,
    ) -> ExecutionResult: ...


class WorkKind(StrEnum):
    READ_ONLY = "read_only"
    WORKSPACE_EDIT = "workspace_edit"
    EXECUTION = "execution"
    NETWORK_SYNC = "network_sync"


class ExecutionPreset(StrEnum):
    AUTO_ROUTE = "auto_route"
    STAGE_PIPELINE = "stage_pipeline"
    DOCKER_SANDBOX = "docker_sandbox"
    CONTAINER_DOCKER = "container_docker"
    AIRGAPPED = "airgapped"
    TRUSTED_HOST = "trusted_host"


@dataclass(frozen=True, slots=True)
class CustomPolicyNeeds:
    preset: ExecutionPreset = ExecutionPreset.AUTO_ROUTE
    focus_profile_id: UUID | None = None
    focus_harness_name: str | None = None
    allow_hosts: tuple[str, ...] = ()
    max_duration_seconds: int | None = None
    max_memory_mb: int | None = None
    sbx_mode: str = "direct_mount"
    pipeline_harnesses: tuple[str, ...] = ()

    def validate(self) -> None:
        if self.sbx_mode not in {"direct_mount", "clone"}:
            raise ValueError("sbx_mode must be direct_mount or clone")
        if self.max_duration_seconds is not None and self.max_duration_seconds <= 0:
            raise ValueError("max_duration_seconds must be positive")
        if self.max_memory_mb is not None and self.max_memory_mb <= 0:
            raise ValueError("max_memory_mb must be positive")

    def document(self) -> dict[str, object]:
        return {
            "preset": self.preset.value,
            "focus_profile_id": str(self.focus_profile_id) if self.focus_profile_id else None,
            "focus_harness_name": self.focus_harness_name,
            "allow_hosts": list(self.allow_hosts),
            "max_duration_seconds": self.max_duration_seconds,
            "max_memory_mb": self.max_memory_mb,
            "sbx_mode": self.sbx_mode,
            "pipeline_harnesses": list(self.pipeline_harnesses),
        }


@dataclass(frozen=True, slots=True)
class PromptPolicyAssessment:
    work_kind: WorkKind
    requirements: TaskRequirements
    suggested_preset: ExecutionPreset
    suggested_hosts: tuple[str, ...]
    suggested_harness_role: str
    rationale: str

    def document(self) -> dict[str, object]:
        return {
            "work_kind": self.work_kind.value,
            "suggested_preset": self.suggested_preset.value,
            "suggested_hosts": list(self.suggested_hosts),
            "suggested_harness_role": self.suggested_harness_role,
            "rationale": self.rationale,
            "requirements": {
                "filesystem": self.requirements.filesystem.value,
                "network": self.requirements.network.value,
                "sensitivity": self.requirements.sensitivity.value,
                "native_processes": self.requirements.native_processes,
                "compiler": self.requirements.compiler,
                "shell": self.requirements.shell,
                "agent_cli": self.requirements.agent_cli,
                "max_duration_seconds": self.requirements.max_duration_seconds,
                "max_memory_mb": self.requirements.max_memory_mb,
                "package_install": self.requirements.package_install,
            },
        }
