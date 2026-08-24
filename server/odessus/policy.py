from __future__ import annotations

from odessus.models import (
    BackendKind,
    ExecutionTier,
    FileSystemAccess,
    NetworkAccess,
    PolicyDecision,
    RepositoryProfile,
    Sensitivity,
    TaskRequirements,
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
        # Backend selection within Tier 2 (addendum 2026-08-24): prefer the
        # cheaper wall (Docker) for ordinary work; high sensitivity demands
        # Firecracker and is blocked rather than downgraded when absent.
        backends = (
            available_tier2_backends
            if available_tier2_backends is not None
            else (BackendKind.FIRECRACKER,)
        )
        extra_reasons: list[str] = []

        if requirements.sensitivity == Sensitivity.HIGH:
            if BackendKind.FIRECRACKER in backends:
                selected_backend = BackendKind.FIRECRACKER
                extra_reasons.append(
                    "high sensitivity requires strong isolation"
                )
            else:
                return PolicyDecision(
                    selected_tier=ExecutionTier.BLOCKED,
                    selected_backend=BackendKind.NONE,
                    reasons=(
                        "strong isolation unavailable for high-sensitivity task",
                    ),
                    denied_capabilities=("firecracker backend",),
                )
        elif BackendKind.DOCKER in backends:
            selected_backend = BackendKind.DOCKER
            extra_reasons.append("container isolation selected")
        else:
            selected_backend = BackendKind.FIRECRACKER

        return PolicyDecision(
            selected_tier=ExecutionTier.TIER2,
            selected_backend=selected_backend,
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
        reasons=tuple(tier1_reasons),
    )
