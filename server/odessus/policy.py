from __future__ import annotations

from dataclasses import replace

from odessus.models import (
    AgentCliProfile,
    AgentProfileReadiness,
    BackendKind,
    CustomPolicyNeeds,
    ExecutionMode,
    ExecutionPreset,
    ExecutionTier,
    FileSystemAccess,
    IsolationMode,
    NetworkAccess,
    PolicyDecision,
    PromptPolicyAssessment,
    RepositoryProfile,
    Sensitivity,
    TaskRequirements,
    WorkKind,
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


_HIGH_SENSITIVITY_SIGNALS = (
    "production secret",
    "private key",
    "prod database",
    "pii",
    "credential rotation",
    "production credentials",
    "secret key",
)
_NETWORK_SIGNALS = (
    "npm install",
    "pip install",
    "uv add",
    "bun add",
    "download",
    "curl",
    "fetch",
    "http://",
    "https://",
    "upgrade dependencies",
    "install package",
    "package",
)
_EXECUTION_SIGNALS = (
    "pytest",
    "swift test",
    "run tests",
    "run the tests",
    "build",
    "compile",
    "lint",
    "verify",
    "benchmark",
    "execute",
    "debug",
    "test suite",
)
_EDIT_SIGNALS = (
    "implement",
    "refactor",
    "fix",
    "add ",
    "create ",
    "write ",
    "edit ",
    "update ",
    "modify ",
    "migrate",
    "remove ",
    "delete ",
    "build ui",
)
_READ_ONLY_SIGNALS = (
    "review",
    "audit",
    "explain",
    "inspect",
    "summarize",
    "analyze",
    "read ",
    "find ",
    "trace",
    "list ",
)


def classify_prompt_requirements(
    prompt: str,
    *,
    custom_needs: CustomPolicyNeeds | None = None,
) -> PromptPolicyAssessment:
    """Derive WorkKind, TaskRequirements, allowlisted hosts, and role from prompt text."""
    if custom_needs is not None:
        custom_needs.validate()

    text = (prompt or "").strip().lower()
    sensitivity = (
        Sensitivity.HIGH
        if any(sig in text for sig in _HIGH_SENSITIVITY_SIGNALS)
        else Sensitivity.LOW
    )

    suggested_hosts: list[str] = []
    if custom_needs and custom_needs.allow_hosts:
        suggested_hosts.extend(custom_needs.allow_hosts)

    has_network = any(sig in text for sig in _NETWORK_SIGNALS)
    has_exec = any(sig in text for sig in _EXECUTION_SIGNALS)
    has_edit = any(sig in text for sig in _EDIT_SIGNALS)
    has_read = any(sig in text for sig in _READ_ONLY_SIGNALS)

    if has_network:
        if any(tok in text for tok in ("pip", "python", "uv ", "pytest", "pypi")):
            suggested_hosts.extend(["pypi.org:443", "files.pythonhosted.org:443"])
        if any(tok in text for tok in ("npm", "bun", "node", "yarn", "pnpm")):
            suggested_hosts.append("registry.npmjs.org:443")
        if "github" in text or "git clone" in text or "gh " in text:
            suggested_hosts.append("github.com:443")
        if not suggested_hosts:
            suggested_hosts.append("pypi.org:443")
        dedup_hosts = tuple(dict.fromkeys(suggested_hosts))
        work_kind = WorkKind.NETWORK_SYNC
        reqs = TaskRequirements(
            filesystem=FileSystemAccess.SCOPED_WRITE,
            network=NetworkAccess.ALLOWLISTED,
            sensitivity=sensitivity,
            native_processes=True,
            shell=True,
            agent_cli=True,
            package_install=True,
            max_duration_seconds=300,
            max_memory_mb=1536,
        )
        preset = ExecutionPreset.DOCKER_SANDBOX
        role = "implementer"
        rationale = "Prompt requires package/network operations; allowlisted egress and scoped write enabled."
    elif has_exec:
        dedup_hosts = tuple(dict.fromkeys(suggested_hosts))
        work_kind = WorkKind.EXECUTION
        needs_compiler = any(tok in text for tok in ("build", "compile", "swift"))
        reqs = TaskRequirements(
            filesystem=FileSystemAccess.SCOPED_WRITE,
            network=NetworkAccess.ALLOWLISTED if dedup_hosts else NetworkAccess.NONE,
            sensitivity=sensitivity,
            native_processes=True,
            compiler=needs_compiler,
            shell=True,
            agent_cli=True,
            max_duration_seconds=300,
            max_memory_mb=1536,
        )
        preset = ExecutionPreset.CONTAINER_DOCKER
        role = "verifier"
        rationale = "Prompt runs builds, tests, or diagnostics; execution and scoped workspace write enabled."
    elif has_edit:
        dedup_hosts = tuple(dict.fromkeys(suggested_hosts))
        work_kind = WorkKind.WORKSPACE_EDIT
        reqs = TaskRequirements(
            filesystem=FileSystemAccess.SCOPED_WRITE,
            network=NetworkAccess.ALLOWLISTED if dedup_hosts else NetworkAccess.NONE,
            sensitivity=sensitivity,
            native_processes=True,
            shell=True,
            agent_cli=True,
            max_duration_seconds=300,
            max_memory_mb=1024,
        )
        preset = ExecutionPreset.STAGE_PIPELINE if "pipeline" in text else ExecutionPreset.AUTO_ROUTE
        role = "implementer"
        rationale = "Prompt edits or implements repository files; scoped workspace write enabled."
    elif has_read:
        dedup_hosts = tuple(dict.fromkeys(suggested_hosts))
        work_kind = WorkKind.READ_ONLY
        reqs = TaskRequirements(
            filesystem=FileSystemAccess.READ_ONLY,
            network=NetworkAccess.ALLOWLISTED if dedup_hosts else NetworkAccess.NONE,
            sensitivity=sensitivity,
            agent_cli=False,
            max_duration_seconds=120,
            max_memory_mb=512,
        )
        preset = ExecutionPreset.AUTO_ROUTE
        role = "architect"
        rationale = "Prompt is read-only inspection/review; least-privilege read-only policy selected."
    else:
        dedup_hosts = tuple(dict.fromkeys(suggested_hosts))
        work_kind = WorkKind.WORKSPACE_EDIT
        reqs = TaskRequirements(
            filesystem=FileSystemAccess.SCOPED_WRITE,
            network=NetworkAccess.ALLOWLISTED if dedup_hosts else NetworkAccess.NONE,
            sensitivity=sensitivity,
            native_processes=True,
            agent_cli=True,
            max_duration_seconds=300,
            max_memory_mb=1024,
        )
        preset = ExecutionPreset.AUTO_ROUTE
        role = "general"
        rationale = "General repository work; balanced scoped-write policy selected."

    if custom_needs is not None:
        duration = custom_needs.max_duration_seconds or reqs.max_duration_seconds
        memory = custom_needs.max_memory_mb or reqs.max_memory_mb
        network = reqs.network
        if custom_needs.preset == ExecutionPreset.AIRGAPPED:
            network = NetworkAccess.NONE
            dedup_hosts = ()
        elif custom_needs.allow_hosts and network == NetworkAccess.NONE:
            network = NetworkAccess.ALLOWLISTED
        reqs = replace(
            reqs,
            network=network,
            max_duration_seconds=duration,
            max_memory_mb=memory,
        )
        if custom_needs.preset != ExecutionPreset.AUTO_ROUTE:
            preset = custom_needs.preset

    reqs.validate()
    return PromptPolicyAssessment(
        work_kind=work_kind,
        requirements=reqs,
        suggested_preset=preset,
        suggested_hosts=dedup_hosts,
        suggested_harness_role=role,
        rationale=rationale,
    )


def decide_with_preset(
    preset: ExecutionPreset,
    requirements: TaskRequirements,
    *,
    agent_profile: AgentCliProfile | None = None,
    repo_profile: RepositoryProfile | None = None,
    launch_acknowledged: bool = False,
    approval_granted: bool = False,
    available_tier2_backends: tuple[BackendKind, ...] | None = None,
    custom_needs: CustomPolicyNeeds | None = None,
) -> PolicyDecision:
    """Resolve policy decision cleanly under an operator preset or auto-route mode."""
    requirements.validate()
    repo = repo_profile or RepositoryProfile()
    repo.validate()
    if custom_needs is not None:
        custom_needs.validate()

    max_duration = max(300, custom_needs.max_duration_seconds or 300) if custom_needs else 300
    max_memory = max(4096, custom_needs.max_memory_mb or 4096) if custom_needs else 4096

    if preset == ExecutionPreset.TRUSTED_HOST:
        if agent_profile is None:
            return PolicyDecision(
                selected_tier=ExecutionTier.BLOCKED,
                selected_backend=BackendKind.NONE,
                reasons=("trusted-host execution requires a connected agent profile",),
                denied_capabilities=("connected agent profile",),
            )
        normalized = replace(
            requirements,
            network=NetworkAccess.HOST_DEFAULT,
            agent_cli=True,
        )
        return decide_trusted_host(
            normalized,
            agent_profile,
            launch_acknowledged=launch_acknowledged,
        )

    if preset == ExecutionPreset.AIRGAPPED:
        normalized = replace(requirements, network=NetworkAccess.NONE)
        backends = tuple(
            b
            for b in (
                available_tier2_backends
                if available_tier2_backends is not None
                else (BackendKind.DOCKER,)
            )
            if b != BackendKind.DOCKER_SANDBOX
        )
        return decide(
            normalized,
            repo,
            approval_granted=approval_granted,
            max_duration_ceiling=max_duration,
            max_memory_ceiling=max_memory,
            available_tier2_backends=backends,
        )

    if preset == ExecutionPreset.CONTAINER_DOCKER:
        network = (
            NetworkAccess.ALLOWLISTED
            if requirements.network == NetworkAccess.HOST_DEFAULT
            else requirements.network
        )
        normalized = replace(
            requirements,
            network=network,
            native_processes=True if not requirements.agent_cli else requirements.native_processes,
            agent_cli=requirements.agent_cli or requirements.native_processes,
        )
        backends = (
            (BackendKind.DOCKER,)
            if available_tier2_backends is None
            else tuple(b for b in available_tier2_backends if b == BackendKind.DOCKER)
        )
        return decide(
            normalized,
            repo,
            approval_granted=approval_granted,
            max_duration_ceiling=max_duration,
            max_memory_ceiling=max_memory,
            available_tier2_backends=backends,
        )

    if preset == ExecutionPreset.DOCKER_SANDBOX:
        if (
            available_tier2_backends is not None
            and BackendKind.DOCKER_SANDBOX not in available_tier2_backends
        ):
            has_docker = BackendKind.DOCKER in available_tier2_backends
            reason = (
                "Docker Sandboxes (sbx) unavailable; container fallback available"
                if has_docker
                else "Docker Sandboxes (sbx) unavailable"
            )
            return PolicyDecision(
                selected_tier=ExecutionTier.BLOCKED,
                selected_backend=BackendKind.NONE,
                reasons=(reason,),
                denied_capabilities=("docker_sandbox backend",),
            )
        network = requirements.network
        if network in (NetworkAccess.NONE, NetworkAccess.HOST_DEFAULT) and (
            requirements.agent_cli or (custom_needs is not None and bool(custom_needs.allow_hosts))
        ):
            network = NetworkAccess.ALLOWLISTED
        normalized = replace(requirements, network=network, agent_cli=True)
        return decide(
            normalized,
            repo,
            approval_granted=approval_granted,
            max_duration_ceiling=max_duration,
            max_memory_ceiling=max_memory,
            available_tier2_backends=(BackendKind.DOCKER_SANDBOX,),
        )

    if preset == ExecutionPreset.STAGE_PIPELINE:
        if agent_profile is not None and (
            available_tier2_backends is None
            or BackendKind.TRUSTED_HOST in available_tier2_backends
        ):
            normalized = replace(
                requirements,
                network=NetworkAccess.HOST_DEFAULT,
                agent_cli=True,
            )
            decision = decide_trusted_host(
                normalized,
                agent_profile,
                launch_acknowledged=launch_acknowledged,
            )
            return replace(
                decision,
                reasons=decision.reasons + ("consecutive multi-harness pipeline",),
            )
        if agent_profile is None:
            return PolicyDecision(
                selected_tier=ExecutionTier.BLOCKED,
                selected_backend=BackendKind.NONE,
                reasons=("stage pipeline requires a connected agent profile",),
                denied_capabilities=("connected agent profile",),
            )
        return decide(
            replace(requirements, agent_cli=True),
            repo,
            approval_granted=approval_granted,
            max_duration_ceiling=max_duration,
            max_memory_ceiling=max_memory,
            available_tier2_backends=available_tier2_backends,
        )

    # AUTO_ROUTE
    if requirements.sensitivity == Sensitivity.HIGH:
        return decide(
            requirements,
            repo,
            approval_granted=approval_granted,
            max_duration_ceiling=max_duration,
            max_memory_ceiling=max_memory,
            available_tier2_backends=available_tier2_backends,
        )
    if (
        available_tier2_backends is not None
        and BackendKind.DOCKER_SANDBOX in available_tier2_backends
        and requirements.network == NetworkAccess.ALLOWLISTED
    ):
        return decide(
            requirements,
            repo,
            approval_granted=approval_granted,
            max_duration_ceiling=max_duration,
            max_memory_ceiling=max_memory,
            available_tier2_backends=available_tier2_backends,
        )
    if (
        available_tier2_backends is not None
        and BackendKind.DOCKER in available_tier2_backends
        and requirements.network in (NetworkAccess.NONE, NetworkAccess.ALLOWLISTED)
        and not requirements.agent_cli
    ):
        return decide(
            requirements,
            repo,
            approval_granted=approval_granted,
            max_duration_ceiling=max_duration,
            max_memory_ceiling=max_memory,
            available_tier2_backends=available_tier2_backends,
        )
    if agent_profile is not None:
        normalized = replace(
            requirements,
            network=NetworkAccess.HOST_DEFAULT,
            agent_cli=True,
        )
        return decide_trusted_host(
            normalized,
            agent_profile,
            launch_acknowledged=launch_acknowledged,
        )
    return decide(
        requirements,
        repo,
        approval_granted=approval_granted,
        max_duration_ceiling=max_duration,
        max_memory_ceiling=max_memory,
        available_tier2_backends=available_tier2_backends,
    )
