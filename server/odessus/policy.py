from __future__ import annotations

from odessus.models import (
    BackendKind,
    ExecutionMode,
    ExecutionTier,
    FileSystemAccess,
    IsolationMode,
    NetworkAccess,
    PolicyDecision,
    RepositoryProfile,
    AgentCliProfile,
    AgentProfileReadiness,
    Sensitivity,
    TaskRequirements,
)


def decide_trusted_host(
    requirements: TaskRequirements,
    profile: AgentCliProfile,
    *,
    launch_acknowledged: bool,
    secret_injection_requested: bool = False,
) -> PolicyDecision:
    """Decide a broad-trust agent launch without impersonating isolation."""
    requirements.validate()
    profile.validate()

    denied_capabilities: list[str] = []
    if profile.readiness != AgentProfileReadiness.CONNECTED:
        denied_capabilities.append("connected agent profile")
    if requirements.network != NetworkAccess.HOST_DEFAULT:
        denied_capabilities.append("trusted-host network must be host_default")
    if requirements.sensitivity == Sensitivity.HIGH:
        denied_capabilities.append("high sensitivity")
    if secret_injection_requested:
        denied_capabilities.append("Odessus secret injection")

    if denied_capabilities:
        return PolicyDecision(
            selected_tier=ExecutionTier.BLOCKED,
            selected_backend=BackendKind.NONE,
            reasons=("trusted-host request violates hard policy",),
            denied_capabilities=tuple(denied_capabilities),
        )

    if not launch_acknowledged:
        return PolicyDecision(
            selected_tier=ExecutionTier.BLOCKED,
            selected_backend=BackendKind.NONE,
            reasons=("trusted-host launch acknowledgement required",),
            denied_capabilities=("trusted-host launch acknowledgement",),
            approval_required=True,
        )

    return PolicyDecision(
        selected_tier=ExecutionTier.TRUSTED_HOST,
        selected_backend=BackendKind.TRUSTED_HOST,
        execution_mode=ExecutionMode.TRUSTED_HOST,
        isolation_mode=IsolationMode.TRUSTED_HOST,
        reasons=("operator acknowledged broad trusted-host execution",),
    )


def decide(
    requirements: TaskRequirements,
    profile: RepositoryProfile,
    *,
    metadata_only: bool = False,
    approval_granted: bool = False,
    max_duration_ceiling: int = 300,
    max_memory_ceiling: int = 4096,
    available_tier2_backends: tuple[BackendKind, ...] | None = None,
) -> PolicyDecision:
    requirements.validate()
    profile.validate()

    if max_duration_ceiling <= 0:
        raise ValueError("max_duration_ceiling must be positive")

    if max_memory_ceiling <= 0:
        raise ValueError("max_memory_ceiling must be positive")

    denied_capabilities: list[str] = []

    if requirements.network == NetworkAccess.UNRESTRICTED:
        denied_capabilities.append("unrestricted network")

    if requirements.network == NetworkAccess.HOST_DEFAULT:
        denied_capabilities.append("host-default network requires trusted-host execution")

    if requirements.max_duration_seconds > max_duration_ceiling:
        denied_capabilities.append("maximum duration exceeded")

    if requirements.max_memory_mb > max_memory_ceiling:
        denied_capabilities.append("maximum memory exceeded")

    if denied_capabilities:
        return PolicyDecision(
            selected_tier=ExecutionTier.BLOCKED,
            selected_backend=BackendKind.NONE,
            reasons=("request exceeds policy limits",),
            denied_capabilities=tuple(denied_capabilities),
        )

    if requirements.sensitivity == Sensitivity.HIGH and not approval_granted:
        return PolicyDecision(
            selected_tier=ExecutionTier.BLOCKED,
            selected_backend=BackendKind.NONE,
            reasons=("high-sensitivity approval required",),
            denied_capabilities=("high sensitivity approval",),
            approval_required=True,
        )

    tier2_reasons: list[str] = []

    if requirements.filesystem == FileSystemAccess.FULL_WORKSPACE:
        tier2_reasons.append("full workspace writes required")

    if requirements.network == NetworkAccess.ALLOWLISTED:
        tier2_reasons.append("allowlisted network requires Tier 2")

    if requirements.native_processes:
        tier2_reasons.append("native processes required")

    if requirements.shell:
        tier2_reasons.append("shell access required")

    if requirements.compiler:
        tier2_reasons.append("compiler access required")

    if requirements.package_install:
        tier2_reasons.append("package installation required")

    if requirements.agent_cli:
        tier2_reasons.append("agent CLI required")

    if tier2_reasons:
        # Prefer Docker for ordinary work. High-sensitivity work requires a
        # strong local VM boundary and never falls back to a container.
        # Firecracker is retired (scope freeze 2026-11-20): never assumed and
        # never selected, even if a caller still reports it available.
        backends = tuple(
            backend
            for backend in (
                available_tier2_backends
                if available_tier2_backends is not None
                else (BackendKind.DOCKER,)
            )
            if backend != BackendKind.FIRECRACKER
        )
        extra_reasons: list[str] = []

        if requirements.sensitivity == Sensitivity.HIGH:
            strong_vm_order = (
                BackendKind.APPLE_VIRTUALIZATION,
                BackendKind.HYPERV,
            )
            selected_backend = next(
                (backend for backend in strong_vm_order if backend in backends),
                None,
            )
            if selected_backend is None:
                return PolicyDecision(
                    selected_tier=ExecutionTier.BLOCKED,
                    selected_backend=BackendKind.NONE,
                    reasons=(
                        "strong isolation unavailable for high-sensitivity task",
                    ),
                    denied_capabilities=("strong VM isolation backend",),
                )
            extra_reasons.append(
                f"{selected_backend.value} strong isolation selected"
            )
        elif (
            BackendKind.DOCKER_SANDBOX in backends
            and requirements.network == NetworkAccess.ALLOWLISTED
        ):
            # A per-session microVM beats a container for allowlisted egress.
            # Never offered for network "none" (sbx cannot guarantee it) and
            # never for high sensitivity until the backend is proven.
            selected_backend = BackendKind.DOCKER_SANDBOX
            extra_reasons.append("microVM sandbox selected for allowlisted network")
        elif BackendKind.DOCKER in backends:
            selected_backend = BackendKind.DOCKER
            extra_reasons.append("container isolation selected")
        else:
            vm_order = (
                BackendKind.APPLE_VIRTUALIZATION,
                BackendKind.HYPERV,
                BackendKind.WSL2,
            )
            selected_backend = next(
                (backend for backend in vm_order if backend in backends),
                None,
            )
            if selected_backend is None:
                return PolicyDecision(
                    selected_tier=ExecutionTier.BLOCKED,
                    selected_backend=BackendKind.NONE,
                    reasons=("no local Tier 2 backend is available",),
                    denied_capabilities=("local Tier 2 backend",),
                )
            extra_reasons.append("local VM isolation selected")

        return PolicyDecision(
            selected_tier=ExecutionTier.TIER2,
            selected_backend=selected_backend,
            execution_mode=ExecutionMode.ISOLATED,
            isolation_mode=_isolation_mode_for(selected_backend),
            reasons=tuple(tier2_reasons) + tuple(extra_reasons),
        )

    if metadata_only:
        return PolicyDecision(
            selected_tier=ExecutionTier.TIER0,
            selected_backend=BackendKind.HOST,
            reasons=("metadata-only request",),
        )

    tier1_reasons = [
        "filesystem access is read-only or scoped",
        "network access is disabled",
        "native execution is not required",
    ]

    if profile.native_dependencies:
        tier1_reasons.append(
            "native dependency signals detected but not required by this task"
        )

    if approval_granted and requirements.sensitivity == Sensitivity.HIGH:
        tier1_reasons.append("high-sensitivity approval granted")

    return PolicyDecision(
        selected_tier=ExecutionTier.TIER1,
        selected_backend=BackendKind.WASMTIME,
        execution_mode=ExecutionMode.ISOLATED,
        isolation_mode=IsolationMode.WASMTIME,
        reasons=tuple(tier1_reasons),
    )


def _isolation_mode_for(backend: BackendKind) -> IsolationMode:
    if backend == BackendKind.DOCKER:
        return IsolationMode.DOCKER
    if backend == BackendKind.DOCKER_SANDBOX:
        return IsolationMode.DOCKER_SANDBOX
    if backend == BackendKind.FIRECRACKER:
        return IsolationMode.FIRECRACKER
    if backend == BackendKind.APPLE_VIRTUALIZATION:
        return IsolationMode.APPLE_VIRTUALIZATION
    if backend == BackendKind.HYPERV:
        return IsolationMode.HYPERV
    if backend == BackendKind.WSL2:
        return IsolationMode.WSL2
    raise ValueError(f"backend is not an isolated executor: {backend}")
