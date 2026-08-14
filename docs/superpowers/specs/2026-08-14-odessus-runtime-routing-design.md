# Odessus Runtime Routing MVP Design

**Date:** 2026-08-14  
**Status:** Approved for specification review  
**Product:** Odessus

## Goal

Prove that Odessus can safely route local-repository work between a constrained Wasmtime fast path and a real Firecracker microVM path according to explicit capability policy, while producing replayable evidence for every decision and execution.

The first MVP is a Python CLI and library. It does not connect an LLM or coding-agent CLI. Predefined task requests and fixture repositories stand in for agent-generated work until the runtime boundary is trustworthy.

## Success criteria

The MVP is successful when all of the following are true:

1. A repository can be profiled without executing repository code.
2. A task request and repository profile produce a deterministic Tier 0, Tier 1, Tier 2, or blocked decision.
3. Tier 1 runs through the Python Wasmtime embedding, with only explicitly granted workspace capabilities and bounded resources.
4. Tier 2 can start and shut down a real Firecracker microVM on a Linux host with KVM, kernel, rootfs, and binary configured.
5. The current macOS host reports missing Firecracker/KVM prerequisites truthfully instead of pretending that a host subprocess is a microVM.
6. The original checkout remains unchanged; all execution uses a disposable session workspace.
7. A JSON evidence record explains the profile, policy decision, runtime, limits, outputs, isolation result, and cleanup result.

## Scope

### In scope

- Python 3.11+ package and `odessus` CLI.
- Tier 0 host metadata and repository profiling.
- Session-specific workspace copies and SHA-256 hashing.
- Capability requirements and deterministic policy decisions.
- A real Wasmtime executor for a small, fixed set of typed operations.
- Firecracker doctor checks and boot/shutdown lifecycle execution.
- JSON evidence and structured failure states.
- Fixture repositories and unit/integration tests.

### Out of scope for this MVP

- LLM inference, Codex/Claude/OpenCode integration, or agent authentication.
- Arbitrary user-supplied JavaScript, Python, shell, or WASM execution.
- Executing repository tests inside the guest microVM.
- Guest command transport, vsock guest agent, or artifact streaming from a guest.
- Dynamic kernel/rootfs image building.
- Network-enabled execution, package installation, autonomous Git merge, or deployment.
- Electron or web UI.
- A host-process fallback that is reported as a microVM.

The guest command channel is milestone five, after the boot/shutdown proof. Its transport will be designed separately around a guest agent and explicit artifact exchange.

## Architecture

```text
Local repository
        |
        v
Repository profiler (Tier 0, no repository code execution)
        |
        v
Disposable session workspace + input hash
        |
        v
Task requirements + repository profile
        |
        v
Deterministic policy engine
        |--------------------------|
        v                          v
Wasmtime executor             Firecracker executor
        |                          |
        |                          +--> Linux/KVM boot probe
        v
Evidence writer + artifact collector
        |
        v
Cleanup and final result
```

The policy engine is the product boundary. Executors do not choose a safer or more capable backend on their own. An executor may report unsupported capabilities, but the orchestrator must record a new policy decision before any escalation.

### Runtime tiers

#### Tier 0 — host metadata

Tier 0 is for non-execution operations such as repository discovery, Git status when available, file listing, hashing, and session setup. The profiler reads manifests and source text but never invokes scripts, test runners, package managers, or repository binaries.

#### Tier 1 — Wasmtime

Tier 1 is for low-risk, deterministic operations:

- bounded file reads and search;
- JSON parsing;
- structured JSON patching;
- static metadata and context generation;
- lightweight validation that does not spawn native processes.

The first worker is a fixed WASM module loaded by `wasmtime-py`. It receives typed operation data and can access only the session workspace capabilities explicitly configured by the host. It is not an arbitrary script runner. No network imports are provided. Workspace paths are validated against the session root before they reach the runtime.

The initial resource contract includes a maximum operation duration, Wasmtime fuel or equivalent interruption budget, maximum input size, maximum output size, and a bounded artifact directory. The exact Wasmtime API configuration is isolated inside the executor adapter so the policy model does not depend on it.

#### Tier 2 — Firecracker

Tier 2 is for work that needs a real Linux environment, including native processes, shell, compiler, package installation, test/build runners, agent CLIs, or full workspace writes. The first implementation only proves lifecycle startup and shutdown.

The adapter accepts configured paths for:

- Firecracker binary;
- uncompressed guest kernel;
- ext4 rootfs image;
- optional jailer binary and runtime directory.

The boot probe creates a session-scoped API socket, starts Firecracker, configures the VM, starts the instance, records readiness timing and process state, then shuts it down and verifies cleanup. No network device is configured in this first probe. Milestone five adds command execution and artifact exchange through a guest agent.

Firecracker is only considered an actual microVM when the host is Linux and the process has read/write access to `/dev/kvm`. On macOS, `odessus microvm doctor` returns a structured unavailable result and the boot command exits with a blocked result. A local subprocess may be used in unit tests as a mocked lifecycle provider, but it is never presented as isolation evidence.

## Domain contracts

The Python package will define focused, serializable models equivalent to the following:

```python
class TaskRequirements:
    filesystem: str              # read_only | scoped_write | full_workspace
    network: str                 # none | allowlisted | unrestricted
    native_processes: bool
    shell: bool
    compiler: bool
    package_install: bool
    agent_cli: bool
    maximum_duration_seconds: int
    maximum_memory_mb: int
    sensitivity: str             # low | medium | high


class RepositoryProfile:
    languages: list[str]
    package_manager: str | None
    test_runner: str | None
    native_dependencies: bool
    docker_files: bool
    lockfiles: list[str]
    repository_size_bytes: int
    estimated_runtime: str       # short | medium | long


class PolicyDecision:
    selected_tier: str            # tier0 | tier1 | tier2 | blocked
    selected_backend: str         # host | wasmtime | firecracker | none
    reasons: list[str]
    denied_capabilities: list[str]
    approval_required: bool


class ExecutionEvidence:
    session_id: str
    input_hash: str
    workspace_hash: str
    backend: str
    isolation_mode: str           # host_metadata | wasmtime | firecracker | unavailable
    limits: dict[str, int | str]
    started_at: str
    finished_at: str
    exit_status: str
    stdout: str
    stderr: str
    artifacts: list[str]
    cleanup_status: str
```

The concrete implementation may use frozen dataclasses and enums, but serialized field names must remain stable for evidence consumers.

The executor boundary is:

```python
class Executor(Protocol):
    def can_run(self, request: ExecutionRequest) -> CapabilityReport: ...
    def execute(self, request: ExecutionRequest) -> ExecutionResult: ...
```

`can_run` is advisory capability inspection. It cannot mutate the workspace or silently select another backend. `execute` must return a result and evidence even when startup, capability, timeout, or cleanup fails.

## Policy rules

The initial policy is deterministic and explainable:

1. Select Tier 0 for metadata-only requests.
2. Select Tier 1 Wasmtime when filesystem access is read-only or scoped-write, network is `none`, native processes/shell/compiler/package installation/agent CLI are all false, and sensitivity is not blocked by approval policy.
3. Select Tier 2 Firecracker when native processes, shell, compiler, package installation, agent CLI, or full-workspace writes are required.
4. Block requests that require unrestricted network, exceed configured duration or memory ceilings, request unsupported capabilities, or require high-sensitivity approval that has not been granted.
5. Never route by extension alone. Repository profile signals may add reasons or raise the selected tier, but task-declared capabilities remain authoritative.
6. Never silently downgrade. If the selected backend cannot run, return a blocked result with the unavailable capability and the original policy decision.

Every decision stores the reasons that led to the tier, denied capabilities, approval state, and the profile snapshot used to make it.

## Repository and workspace safety

The profiler operates on the user-provided path with read-only intent. It recognizes common manifests and lockfiles—`package.json`, `pyproject.toml`, `Cargo.toml`, `go.mod`, `Makefile`, Docker files, and test scripts—using bounded reads. It never runs a discovered command.

Before execution, Odessus creates a temporary session directory and copies the repository into it without following symlinks outside the source root. The original checkout hash is recorded before and after the run. All executor paths are resolved and checked to remain inside the session root or explicitly configured runtime asset directories.

The session directory owns its artifacts, event log, workspace copy, and cleanup lifecycle. A failed cleanup is itself evidence and causes the final result to be marked incomplete or blocked.

## Evidence format

Each session writes:

- `decision.json` — task requirements, profile snapshot, policy decision, and denied capabilities;
- `events.jsonl` — ordered lifecycle events such as `session_created`, `backend_started`, `limit_applied`, `backend_unavailable`, `execution_finished`, and `cleanup_finished`;
- `result.json` — final status, exit information, artifact paths, and cleanup status;
- bounded stdout/stderr files when the backend produces output.

Evidence must include enough information to answer:

- Which backend was selected and why?
- Which capabilities were granted and denied?
- Which workspace and input hashes were used?
- Did the selected runtime actually start?
- What limits were applied?
- Did the runtime finish, fail, or become unavailable?
- Was the original repository untouched?
- Was the disposable session cleaned up?

## CLI surface

```text
odessus profile <repository>
odessus decide --repository <repository> --task <task.json>
odessus wasm probe --repository <repository>
odessus microvm doctor
odessus microvm boot --session <session.json>
```

Commands print human-readable summaries by default and support a JSON output mode for automation. The CLI is a thin adapter over the package services; policy and executor behavior must be testable without invoking the CLI.

## Test strategy

The repository will contain a small fixture project with representative manifests, source files, a JSON configuration file, and a declared native dependency signal. Predefined task fixtures cover:

- exported-function or source metadata analysis → Tier 1;
- structured JSON configuration patch → Tier 1;
- native test/build request → Tier 2;
- unrestricted network or unsupported capability → blocked;
- mixed analysis/execution task → separate policy requests rather than an implicit fallback.

Unit tests will cover:

- manifest/profile detection without command execution;
- path traversal and symlink escape rejection;
- deterministic policy decisions and decision reasons;
- original-checkout hash preservation;
- evidence serialization and event ordering;
- Wasmtime capability and output limits;
- Firecracker doctor results for missing prerequisites;
- unavailable-backend behavior with no fallback.

The Wasmtime smoke test runs wherever the Python dependency is installed. The Firecracker integration test is opt-in and runs only when all of the following environment variables point to valid assets:

```text
ODESSUS_FIRECRACKER_BIN
ODESSUS_FIRECRACKER_KERNEL
ODESSUS_FIRECRACKER_ROOTFS
```

On a non-Linux host or without accessible `/dev/kvm`, the integration command must report `blocked` or `unavailable`, not `passed` and not `skipped without explanation`.

## Implementation milestones

1. **Core and policy:** package layout, models, profiler, workspace manager, policy engine, evidence writer, and fixture data.
2. **Wasmtime:** dependency, fixed worker module, scoped capability setup, limits, typed operation execution, and evidence.
3. **Firecracker lifecycle:** doctor checks, API-socket client, boot configuration, lifecycle timing, shutdown, and cleanup.
4. **End-to-end CLI:** profile, decide, Wasmtime probe, microVM doctor, and microVM boot commands with JSON output.
5. **Guest execution follow-up:** separate design for guest agent, vsock transport, command execution, artifact collection, and test/build tasks.

Each milestone must have focused tests and must preserve the explicit distinction between real isolation, unavailable isolation, and mocked lifecycle tests.

## Risks and decisions

- **macOS development host:** Wasmtime is locally usable, but Firecracker requires a Linux/KVM environment. The MVP therefore includes a real Linux integration path and a truthful local doctor result rather than a fake local VM.
- **Runtime assets:** kernel and rootfs images are environment-owned inputs, not committed binaries. The repository documents their required paths and validates them before boot.
- **Wasmtime worker maturity:** the first worker uses a fixed typed operation surface. Arbitrary WASM or repository code is intentionally deferred until capability and resource semantics are measured.
- **No silent escalation:** an unsupported fast-path operation requires a fresh policy decision for Tier 2. This keeps escalation visible and auditable.
- **No agent dependency:** predefined tasks prove the execution plane independently of model quality, provider credentials, and agent CLI behavior.

## Acceptance checklist

- [ ] `odessus profile` profiles a fixture without executing its scripts.
- [ ] `odessus decide` emits deterministic Tier 0/1/2/blocked decisions with reasons.
- [ ] A real Wasmtime smoke test executes a fixed operation and produces evidence.
- [ ] The original repository hash is unchanged after every test session.
- [ ] `odessus microvm doctor` accurately reports this Mac as unable to run Firecracker directly.
- [ ] A Linux/KVM integration environment can boot and shut down a configured Firecracker microVM.
- [ ] Missing Firecracker prerequisites produce a blocked result with cleanup evidence.
- [ ] No host subprocess is labeled `firecracker` or `microvm` unless a real configured Firecracker process started.
- [ ] The guest command/artifact channel remains explicitly deferred to the next milestone.

## References

- [Firecracker getting started](https://github.com/firecracker-microvm/firecracker/blob/main/docs/getting-started.md)
- [Firecracker development machine setup](https://github.com/firecracker-microvm/firecracker/blob/main/docs/dev-machine-setup.md)
- [Wasmtime Python embedding](https://github.com/bytecodealliance/wasmtime-py)
