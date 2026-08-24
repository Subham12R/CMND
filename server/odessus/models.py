from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from odessus.evidence import EvidenceWriter

class FileSystemAccess(StrEnum):
    READ_ONLY = "read_only"
    SCOPED_WRITE = "scoped_write"
    FULL_WORKSPACE="full_workspace"

class NetworkAccess(StrEnum):
    NONE = "none"
    ALLOWLISTED = "allowlisted"
    UNRESTRICTED = "unrestricted"

class Sensitivity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

class EstimatedRuntime(StrEnum):
    SHORT = "short"
    MEDIUM = "medium"
    LONG = "long"


class ExecutionTier(StrEnum):
    TIER0 = "tier0"
    TIER1 = "tier1"
    TIER2 = "tier2"
    BLOCKED = "blocked"

class BackendKind(StrEnum):
    HOST = "host"
    WASMTIME = "wasmtime"
    FIRECRACKER = "firecracker"
    DOCKER = "docker"
    NONE = "none"
 
 
@dataclass(frozen=True, slots=True)
class PolicyDecision:
    selected_tier: ExecutionTier
    selected_backend: BackendKind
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
