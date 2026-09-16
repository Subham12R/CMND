# Phase 1 — Trusted-Host TUI MVP

## Current phase and status

**Status:** In progress — the local control store, profile lifecycle, trusted-host control plane, stdio adapter, and partial OpenTUI operator path are implemented; approvals, extensions, other execution targets, and the harmless end-to-end proof remain.
**Primary spec:** `../specs/2026-08-27-trusted-host-control-plane-mvp.md`  
**Completion condition:** all Phase 1 acceptance criteria pass on the local
macOS development host with a harmless fixture agent; no real provider account
is required for automated verification.

**Completed prerequisite (2026-08-27):** native PostgreSQL 17 with pgvector
0.8.6 is running through `~/.odessus/postgres-socket`; `listen_addresses` is
empty, TCP readiness fails, and the owner-controlled `odessus` database has
`vector` installed. PostgreSQL 16 was installed during initial setup but is
unused; it is intentionally left untouched pending a separate cleanup decision.

## Objective

Ship the first operator-facing Odessus product: a local OpenTUI TUI backed by
native PostgreSQL+pgvector that centrally discovers/connects agent CLI
profiles, runs real bounded Wasmtime analysis and OrbStack-first offline Docker
commands, reports Apple Virtualization.framework readiness for ARM64 Linux VMs,
launches approved trusted-host sessions in disposable workspaces, displays
state/output, and handles cooperative approvals without requiring the operator
to open a child terminal.

## Deliverables

- `odessus tui`: local macOS arm64 OpenTUI React operator platform; no HTTP/TCP
  listener; bounded stdio adapter to the Python control plane.
- Native PostgreSQL+pgvector control store through a local Unix socket only.
- Generic agent CLI discovery and explicit profile connection.
- Trusted-host process supervisor with process-group timeout/cancellation,
  evidence, workspace isolation, and four-session capacity limit.
- Central five-minute approval queue.
- Local, versioned extension-manifest registry with scoped application only.
- Wasmtime task view, OrbStack-first Docker task view, and Apple
  Virtualization.framework readiness with truthful isolation evidence.
- Explicitly materialized digest-pinned Docker image registry.
- Tests, harmless fixture agent, user setup guide, and a deferred-work roadmap.

## In scope

- macOS only.
- Native local PostgreSQL+pgvector installed/configured before the TUI starts;
  no SQLite fallback and no Docker-hosted database.
- Known PATH discovery for `pi`, `opencode`, `codex`, and `claude`; one
  user-selected custom executable path.
- Existing local authentication owned by each CLI.
- Profile readiness based on executable/version probe plus explicit operator
  confirmation.
- Session launch from TUI: connected profile + repository + prompt + explicit
  trusted-host acknowledgement.
- Cooperative permissions, not raw host isolation.
- Session-scoped extension application through a compatible adapter.

## Out of scope

- Provider OAuth, credential/token storage, membership/billing validation, or
  account telemetry.
- Web/desktop/remote interfaces, multi-user access, and cloud synchronization.
- Linux/Windows support.
- Automatic skill/MCP download or installation, global extension promotion,
  or cross-agent configuration translation.
- Docker allowlisted networking and arbitrary host network enforcement.
- Embedding generation or vector similarity search; pgvector schema support is
  included, but no embedding provider/model is introduced.
- Firecracker changes, SSH, VPS/VDS, or remote execution. Existing
  Firecracker code and tests remain retained for later Linux/KVM use.
- Strong enforcement of an arbitrary third-party agent's direct host calls.

## Decisions

| Decision | Phase 1 rule |
| --- | --- |
| Operator platform | OpenTUI React on Bun; it makes no policy decisions and opens no network listener. |
| Control store | Native macOS PostgreSQL+pgvector on Unix socket only; transactional data governs policy, never vector similarity. |
| Execution targets | Wasmtime, OrbStack-first Docker, Apple Virtualization.framework ARM64 Linux VMs, and trusted host. Firecracker remains deferred and retained. |
| Connected account | An operator-confirmed local CLI profile, not a stored provider credential or verified subscription. |
| Execution | Explicit per-session `trusted_host`; visually and evidentially non-isolated. |
| Sensitive work | High sensitivity selects an available Apple Virtualization executor, then retained Firecracker on Linux/KVM; otherwise it is blocked, never downgraded. |
| Network | Trusted-host requires `host_default`; Docker uses `none`; `allowlisted` remains blocked until enforceable. |
| Secrets | Odessus secret-store injection into trusted-host sessions is blocked. |
| Approval | One central, typed, expiring queue; request identifies agent and reason. |
| Image supply | Docker images are explicitly materialized and digest-pinned before selection; sessions never pull. |
| Extension scope | Local manifest, explicit approval, per-session/profile application only; no global mutation. |
| Capacity | Four active sessions; overflow is refused, never silently queued. |
| Evidence | Prompt digest only; bounded local logs retained until operator deletion. |

## Contract and ownership

`ControlPlane` is the module at the main seam. The TUI is its adapter; future
desktop applications must use the same interface rather than reimplementing
policy or process handling. PostgreSQL is the authoritative implementation of
the control-store seam; pgvector fields are not authorization inputs.

```text
ControlPlane
  discover_profiles() -> list[DiscoveredExecutable]
  connect_profile(draft, operator_confirmation) -> AgentCliProfile
  probe_profile(profile_id) -> AgentCliProfile
  list_execution_targets() -> list[ExecutionTargetStatus]
  register_docker_image(reference) -> DockerImage
  register_extension(path) -> ExtensionManifest
  apply_extension(extension_id, profile_id, session_id) -> ExtensionApplication
  launch_session(request, trusted_host_confirmation) -> ManagedSession
  list_sessions() -> list[ManagedSession]
  cancel_session(session_id, reason) -> ManagedSession
  submit_capability_request(session_id, request) -> CapabilityRequest
  list_pending_approvals() -> list[CapabilityRequest]
  decide_approval(request_id, decision, scoped_grant) -> CapabilityRequest
  read_session_output(session_id, cursor) -> OutputPage
```

The control plane owns PostgreSQL state transitions, filesystem permissions,
workspaces, process groups, timeout/cancellation, evidence, and recovery. The
TUI owns only rendering and translation of operator gestures to typed calls.
The deterministic policy owns permission eligibility; an LLM/router may request
but never grant a capability.

## Implementation order

### Milestone 1 — Domain contracts and PostgreSQL+pgvector store

**Objective:** establish typed terms before any process launches.

**Likely paths:**

- Modify `server/odessus/models.py` — add `ExecutionMode`, `host_default`,
  profile/session/approval/extension models, and explicit serializable states.
- Create `server/odessus/control_store.py` — local Unix-socket PostgreSQL
  connection validation, pgvector migration, atomic transitions, and restart
  reconciliation; no SQLite fallback.
- Modify `pyproject.toml`/`uv.lock` — add a PostgreSQL driver after its exact
  supported version is selected. OpenTUI remains a Milestone 7 dependency.
- Modify `server/odessus/agent_schema.py` and `server/odessus/tasks.py` — add
  explicit trusted-host fields without changing legacy task semantics.
- Test `tests/unit/test_control_store.py`, `tests/unit/test_models.py`, and
  `tests/unit/test_tasks.py`.

**Progress:** `ControlStore.health()` reports ready, missing-`vector`, and
unavailable states without exposing connection details. `ControlStore.initialize()`
applies the idempotent version-1 migration ledger, version-2 agent-profile
table, version-3 managed-session table, version-4 capability-request table,
version-5 one-use approval-grant table, and version-6 bounded denial-reason
column under a transaction-scoped advisory lock. It creates queued sessions exactly
once and atomically cancels only
active sessions, so a terminal session cannot be resurrected; a
supervisor-owned positive PID moves only queued sessions to running, and a
valid pending request then moves only running sessions to approval-pending. It also lists
validated durable sessions newest first. `AgentCliProfile` owns the
credential-free, absolute-executable, tokenized-launch-template
contract, and `ControlStore` upserts and reloads validated profiles with
parameterized SQL. Unit tests plus live Unix-socket initialization/retry and
temporary-database profile/session round-trip checks pass.

**Progress (policy):** isolated decisions emit explicit execution/isolation
modes. The dedicated trusted-host decision path requires a connected profile,
`network: host_default`, a per-launch operator acknowledgement, and no Odessus
secret injection; it hard-blocks high sensitivity and never represents the
result as Docker or Firecracker. Typed approval requests are timezone-aware,
scoped, and capped at five minutes; grants are local-operator and one-use.

**Remaining acceptance:** durable approval expiry transitions and
cancellation-race behavior, broad/expired grants, relative profile paths, and
invalid state paths are rejected deterministically.

### Milestone 2 — Policy and approval broker

**Objective:** represent trusted-host truthfully and centralize human decisions.

**Likely paths:**

- Modify `server/odessus/policy.py` — select/block `trusted_host` by the MVP
  rules; retain never-downgrade behavior.
- Create `server/odessus/approvals.py` — request validation, five-minute
  expiry, one-session scope, approve/deny/cancel race handling.
- Modify `server/odessus/evidence.py` and `session.py` — evidence events and
  structured blocked results.
- Test `tests/unit/test_policy.py`, `tests/unit/test_approvals.py`, and
  `tests/unit/test_session.py`.

**Acceptance:** no TUI action can grant high sensitivity, secret injection,
non-`host_default` networking, or an expired/cross-session request.

### Milestone 3 — Profiles and extension registry

**Objective:** let the operator deliberately choose a usable local agent CLI.

**Likely paths:**

- Create `server/odessus/profiles.py` — bounded PATH discovery, custom path
  validation, `--version` probe, explicit connection state.
- Create `server/odessus/extensions.py` — local manifest validation, SHA-256,
  compatibility result, session-scoped application plan.
- Test `tests/unit/test_profiles.py` and `tests/unit/test_extensions.py`
  using fake executables and fixture manifests only.

**Acceptance:** discovery never scans arbitrary directories or invokes a
provider; an unconfirmed/failed profile cannot launch; unsupported extensions
stay visible and unapplied.

### Milestone 4 — Wasmtime and Docker execution integration

**Objective:** expose real existing isolation adapters through the control
plane before adding trusted-host agent sessions.

**Likely paths:**

- Modify `server/odessus/wasmtime_executor.py`, `docker_executor.py`,
  `container_runtime.py`, `session.py`, and `control_plane.py` — prefer a
  running OrbStack context without mutating global Docker state, then fall back
  to another reachable Docker-compatible daemon.
- Create `server/odessus/images.py` — validate explicit Docker image
  materialization, resolve immutable digest, and reject tag-only session use.
- Modify `server/odessus/policy.py` — block Docker allowlisted egress with a
  named reason; never replace it with bridge networking.
- Test `tests/unit/test_images.py`, `tests/unit/test_docker_executor.py`,
  `tests/unit/test_wasmtime_executor.py`, `tests/unit/test_policy.py`, and
  control-plane tests.

**Acceptance:** a real Wasmtime task emits `wasmtime` evidence; an opt-in real
Docker task runs only from a registered digest-pinned image with `--network
none`, no default network interface, preserved checkout, runtime-kind evidence,
and cleanup evidence. OrbStack wins when running, without `docker context use`.

### Milestone 4b — Apple Virtualization.framework executor

**Objective:** run per-session lightweight ARM64 Linux VMs on the Apple Silicon
Mac mini without conflating framework presence with a working executor.

**Likely paths:** `server/odessus/apple_virtualization.py`, a signed/built Swift
helper using Virtualization.framework, immutable ARM64 kernel/rootfs assets,
and opt-in lifecycle integration tests. Firecracker files are untouched.

**Acceptance:** readiness reports host-capable and executor-available
separately; a fixture command runs inside a real ARM64 Linux VM with bounded
artifacts and cleanup evidence; no host subprocess/container is labeled
`apple_virtualization`.

### Milestone 5 — Trusted-host supervisor

**Objective:** supervise a host child process without calling it isolated.

**Likely paths:**

- Create `server/odessus/host_process.py` — argv-only process launch in a new
  macOS process group, bounded stdout/stderr capture, timeout, pause/resume,
  cancellation, and descendant cleanup.
- Create `server/odessus/trusted_host_executor.py` — existing `Executor`
  adapter and capability reporting.
- Modify `server/odessus/workspace.py`, `session.py`, and `evidence.py` only
  where lifecycle ownership requires it.
- Test `tests/unit/test_host_process.py` and
  `tests/unit/test_trusted_host_executor.py` with harmless Python fixture
  commands.

**Acceptance:** timeout/cancel cleans the process group; original checkout
hash is unchanged; output and prompt handling are bounded; evidence says
`trusted_host` and `network_enforcement: none`.

### Milestone 6 — Control-plane composition and recovery

**Objective:** make the prior modules one coherent operator service.

**Likely paths:**

- Create `server/odessus/control_plane.py` — compose store, policy, profiles,
  approval broker, workspace/session lifecycle, and supervisor.
- Modify `server/odessus/cli.py` — add only the `tui` launcher and an internal
  cooperative approval helper; do not create a second human approval CLI.
- Test `tests/unit/test_control_plane.py` and recovery scenarios.

**Acceptance:** four active sessions are visible and a fifth is refused;
restart invalidates pending approval and reconciles a process as failed or
cancelled rather than silently resuming it.

### Milestone 7 — OpenTUI TUI

**Objective:** provide the agreed single operator platform.

**Current checkpoint:** the Bun/OpenTUI adapter starts one bounded Python stdio
process and currently supports F1 Overview launch, F2 known-profile
probe/connect, F3 managed-session selection/detail, bounded live output,
evidence paths, and F7 cancellation. Trusted-host acknowledgement is explicit
per launch, and the UI displays that provider authentication is not verified.
F4 approval actions, F5 extension actions, custom executable selection, and
non-trusted-host execution-target views remain pending. See
`docs/phase-1-operator-guide.md` for the current operator workflow.

**Likely paths:**

- Create `tui/` with TypeScript/TSX ESM, `@opentui/react`, `@opentui/core`,
  and React 19.2.0; use Bun 1.3.0+ on macOS arm64 (Node requires 26.4.0+
  and `--experimental-ffi`). Configure `jsxImportSource: "@opentui/react"`.
- Add a versioned, bounded JSON-lines stdio adapter; do not expose HTTP/TCP or
  move policy into TypeScript.
- Test renderer state with OpenTUI's testing APIs and contract-test the Python
  stdio boundary; avoid policy tests coupled to rendering.

**Required views:** profiles/discovery, connected profile detail, launch form,
session list/detail, output tail, approval queue/detail, extension registry,
and cancellation confirmation.

**Acceptance:** the TUI exposes no web listener; every launch requires profile,
repository, prompt, and trusted-host acknowledgement; approval detail displays
requesting agent, capability, scope, reason, expiry, and allow/deny action.

### Milestone 8 — End-to-end proof and operator guide

**Objective:** prove the MVP without provider credentials or a real account.

**Likely paths:**

- Create harmless fake-agent/profile/extension fixtures under `tests/fixtures/`.
- Create opt-in macOS integration tests covering Wasmtime evidence, Docker
  offline/digest evidence, and discovery → connection → trusted-host
  cooperative approval → output → cancellation/cleanup.
- Create `docs/phase-1-operator-guide.md` with Pi/OpenCode/Codex/Claude setup
  instructions that explicitly state authentication is external to Odessus.
- Update `docs/superpowers/roadmap.md` status and unresolved risks.

**Acceptance:** all unit tests pass; the opt-in proof passes using a harmless
fixture; operator documentation lets a user connect an already-authenticated
CLI without entering a credential into Odessus.

## Verification strategy

- Run the targeted test file before and after each milestone, then run the
  whole suite using the project convention:

  ```bash
  PYTHONPATH=server uv run --no-project --with pytest --with wasmtime \
    python -m pytest server/odessus -q
  ```

- The macOS integration proof is opt-in and must use only a fixture process.
- Exercise denied, expired, cancellation, timeout, restart, and cleanup paths;
  successful launches alone are insufficient.
- Inspect evidence JSON/JSONL and `git diff --check` after each milestone.

## Known risks

- A trusted-host session is not a security sandbox. Its broad trust warning and
  high-sensitivity block are product requirements, not optional UI text.
- Third-party agent CLIs do not all expose compatible auth/status, skills, or
  MCP configuration interfaces. Unsupported profiles/extensions must fail
  visibly rather than receive guessed configuration.
- Process-tree cleanup and pause/resume are macOS-specific in this phase;
  platform support must not be implied elsewhere.
- Agent output may contain sensitive project content. Retention is local and
  bounded, but the operator must choose repositories/prompts accordingly.
- The current local Docker daemon is unavailable. Docker proof is a Phase 1
  blocked prerequisite until the operator starts/configures it and explicitly
  materializes a permitted image.

## Open decisions

None block Phase 1 design. PostgreSQL+pgvector native setup and Docker image
materialization are operator prerequisites; provider-specific adapters are
discovered and scoped only when their configuration contracts are verified.

## Next checkpoint

Approve this phase document as the implementation contract, then begin
Milestone 1 test-first. Before implementation, complete the repo’s issue
tracker bootstrap if ticket-oriented engineering skills will be used.

## Sources

- `../specs/2026-08-27-trusted-host-control-plane-mvp.md`
- `../specs/2026-08-24-container-tier-and-remote-firecracker-addendum.md`
- `../../agents.md`
- `../roadmap.md`
