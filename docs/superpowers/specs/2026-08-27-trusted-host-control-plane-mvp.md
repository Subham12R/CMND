# Odessus Trusted-Host TUI Control Plane MVP

**Date:** 2026-08-27  
**Status:** Approved MVP direction  
**Parent:** `2026-08-14-odessus-runtime-routing-design.md`  
**Phase plan:** `../phases/2026-08-27-phase-1-trusted-host-tui-mvp.md`  
**Deferred roadmap:** `../roadmap.md`

## Purpose

Deliver a single-user macOS MVP that lets an operator discover, connect,
launch, observe, pause, cancel, and approve **Odessus-managed** work from one
local terminal UI (TUI). The OpenTUI adapter governs four execution targets:
Wasmtime for bounded analysis, OrbStack-first Docker for isolated offline native
commands, Apple Virtualization.framework for lightweight ARM64 Linux VMs on
Apple Silicon, and explicitly non-isolated trusted-host sessions for existing
locally authenticated agent CLIs—Pi, OpenCode, Codex, Claude, or a compatible
custom executable. Odessus stores no provider credentials.

Apple Virtualization.framework is the local macOS strong-isolation direction.
Firecracker remains intact as a deferred Linux/KVM backend; this change neither
deletes nor relabels any Firecracker implementation or evidence.

## Product boundary

Odessus is the session supervisor and deterministic policy decision point. An
external agent CLI is a child process, not an authority.

- A model or subagent may submit a typed capability request.
- Only the local operator may approve an approval-gated request.
- Deterministic policy code validates every request before it enters the TUI
  queue.
- Hard policy denials cannot be overridden by an approval.
- The TUI is a presentation adapter over the control plane and contains no
  permission policy.

## MVP scope

### Included

1. A local OpenTUI React application on macOS that lists Odessus-managed
   sessions, their selected isolation mode, state, bounded live output,
   approvals, cancellation action, and evidence locations. It opens no
   listener or browser UI and talks to the Python control plane over bounded
   local stdio messages, not TCP.
2. Agent CLI discovery from known executable names on `PATH` (`pi`, `opencode`,
   `codex`, `claude`) plus one operator-selected custom executable path.
3. Explicit profile connection: discovery → executable/version probe → operator
   selection → operator confirmation. “Connected” never means provider
   membership or authentication has been independently verified.
4. Generic profiles using an absolute executable and a tokenized argument-vector
   launch template; prompt and workspace are arguments, never shell text.
5. Disposable repository workspaces, evidence, bounded concurrency, timeout
   handling, process-group cancellation, and original-checkout hash
   verification.
6. An explicit trusted-host acknowledgement for every launch.
7. A typed, expiring central approval queue for cooperative child agents.
8. Registration of local, versioned skill/MCP extension manifests and explicit
   per-profile, per-session application when a compatible adapter exists.
9. Native local PostgreSQL with pgvector as the control store, accepting only
   Unix-socket connections; no SQLite control store and no database TCP
   listener.
10. A Wasmtime task view for existing bounded typed operations and an
    OrbStack-first Docker task view for policy-approved commands with
    `--network none`; Docker Desktop or another compatible daemon is fallback.
11. Digest-pinned, operator-materialized Docker images whose digest and runtime
    kind (`orbstack`, `docker_desktop`, or `docker_compatible`) are recorded.
12. A truthful Apple Virtualization.framework readiness seam for per-session
    ARM64 Linux VMs; host capability is distinct from an installed executor.
13. Owner-only local state and restart recovery that never resurrects an
    approval or assumes an untracked process is safe to resume.

### Excluded

- Firecracker changes, remote SSH control, VDS/VPS provisioning, or presenting
  an unavailable Apple VM executor as working isolation.
- Linux and Windows support; Phase 1 targets the current macOS host only.
- SQLite, a Docker-hosted database, a database TCP listener, or automatic
  PostgreSQL/pgvector installation.
- A web dashboard, desktop application, remote listener, public listener,
  multi-user service, account system, cloud synchronization, or browser OAuth
  callback.
- Collection, display, or persistence of provider credentials. Existing local
  CLI authentication remains owned by the operator and provider tooling.
- Automated verification of subscription, membership, billing, or provider
  authentication status.
- Claiming that trusted-host processes have no network, allowlisted network,
  container, VM, or secret isolation.
- Automated extension downloads, package installs, global configuration
  changes, or cross-agent format translation.
- Enforcement of an arbitrary third-party CLI's internal tool calls. That
  requires brokered tools or an isolated executor and is deferred.
- Docker bridge networking. A bridge is not an allowlist and must not be
  represented as one.

## Trust model and guardrails

A trusted-host session is an explicit broad trust grant. Its child process can
use the host privileges available to the launching macOS user. Odessus can
supervise its lifecycle but cannot prevent a third-party CLI from making
direct host/network calls after launch.

Therefore:

- The TUI must show `isolation_mode: trusted_host` prominently before every
  launch and in every session detail view.
- A trusted-host session uses only `network: host_default`; it must never claim
  `none` or `allowlisted` enforcement.
- `sensitivity: high` is always blocked on trusted-host execution, including
  after operator approval. It requires a later strong-isolation executor.
- Odessus's secret store is never injected into a trusted-host process.
- The process receives a copied workspace as working directory, never the
  original checkout.
- Launch templates are tokenized `argv`; `shell=True`, string command
  interpolation, and inherited arbitrary command text are forbidden.
- The TUI may grant only approval-gated capabilities, never hard-denied policy
  capabilities.
- Session capacity, duration, output size, and cancellation are supervisor
  responsibilities. An unprovable platform limit is recorded as degraded,
  never claimed as enforced.

## Agent CLI profiles and account connection

“Connect an account” means registering an already locally authenticated CLI
profile; Odessus receives no account password, OAuth token, API key, or
provider cookie.

```text
AgentCliProfile
  id: UUID
  display_name: string
  executable: absolute resolved path
  version_argv: tuple[string, ...]
  launch_argv_template: tuple[string, ...]
  allowed_placeholders: {prompt, workspace}
  readiness: detected | executable_ready | connected | unavailable
  operator_confirmed_at: timestamp | null
  created_at / updated_at
```

Discovery only finds an executable. The operator chooses whether to connect
it. A short `version_argv` probe establishes `executable_ready`; the operator
then confirms `connected`. The UI must say that provider authentication,
membership, and billing are **not verified**. A later phase may add a
provider-specific, documented status probe.

A template item remains one argument after placeholder substitution. The only
MVP placeholders are `{prompt}` and `{workspace}`. The control-plane store
rejects a relative/missing executable, unsupported placeholders, duplicate
profile identity, or a shell wrapper.

## Extensions

```text
ExtensionManifest
  id: UUID
  name: string
  version: string
  source_path: absolute local path
  kind: skill | mcp
  content_digest: sha256 string
  compatible_profile_kinds: tuple[string, ...]
  status: registered | unsupported | applied | failed
```

An extension is local and versioned. Registration computes a digest and shows
its source/path/target before application. Application requires a compatible
profile adapter and an explicit operator approval. MVP application is scoped
to a session workspace/profile configuration; it must not modify global user
or provider configuration. An unsupported format remains visible as
`unsupported`, not silently copied or translated.

## Session and approval contracts

```text
ManagedSession
  id: UUID
  profile_id: UUID
  repository: absolute path
  workspace: absolute path
  prompt_digest: sha256 string
  execution_mode: trusted_host
  isolation_mode: trusted_host
  state: queued | running | approval_pending | completed | failed | cancelled | expired
  process_id: integer | null
  started_at / finished_at
  evidence_directory: path

CapabilityRequest
  id: UUID
  session_id: UUID
  requesting_agent: profile id and display name
  capability: workspace_write | package_install | network | secret | subprocess
  scope: JSON object
  justification: bounded string
  requested_at: timestamp
  expires_at: timestamp
  status: pending | approved | denied | expired

ApprovalGrant
  id: UUID
  request_id: UUID
  session_id: UUID
  approved_by: local_operator
  scope: JSON object
  one_use: boolean
  expires_at: timestamp
  decision_at: timestamp
```

The default approval expiry is five minutes. When a cooperative agent submits
a request, the supervisor moves the session to `approval_pending` and pauses
its managed process group. Approving resumes it; denying returns a bounded
reason to the cooperative caller so it can choose an alternative; expiration
is a denial recorded in evidence. Cancellation wins over an approval race.

This protocol is cooperative for third-party agent CLIs. The launch and
process lifecycle are enforced; individual capability grants become technically
enforceable only when an Odessus-mediated adapter/broker owns that capability.

## Execution targets and policy changes

Add explicit execution/network values instead of reinterpreting existing
semantics:

```text
execution_mode: isolated | trusted_host
network: none | allowlisted | host_default | unrestricted
```

The TUI chooses only among targets supported by the deterministic policy:

| Target | MVP operation | Isolation truth |
| --- | --- | --- |
| Wasmtime | Existing bounded inspection/analysis operation | `wasmtime`; no agent CLI or native command execution |
| Docker | Policy-approved native command in a copied workspace; explicit OrbStack context first, compatible Docker fallback | `docker`; isolated container with `--network none` or the enforced internal-proxy allowlist path |
| Apple Virtualization | High-sensitivity/native work in a per-session ARM64 Linux VM when its executor is installed | `apple_virtualization`; Virtualization.framework VM, never a container label |
| Trusted host | Connected agent CLI profile using a copied workspace | `trusted_host`; broad explicit host trust, not isolation |

Trusted-host policy rules:

1. The TUI requires an explicit launch acknowledgement for every session.
2. `network` must be `host_default`.
3. High sensitivity is blocked, regardless of approval.
4. Odessus secret injection is blocked.
5. A missing supervisor, invalid/unconnected profile, expired approval, or
   unsupported extension creates a structured blocked result; it never selects
   a different backend.
6. The decision/evidence records `trusted_host`; it never impersonates Docker
   or Firecracker.

Existing `none` and `allowlisted` values remain isolation requirements. Docker
uses `--network none` for `none` and the per-session internal-network proxy
adapter for `allowlisted`; incomplete enforcement remains blocked. Runtime
discovery addresses the `orbstack` Docker context explicitly when OrbStack is
running and never mutates the operator's global Docker context. Docker images
are never pulled during a session: an operator explicitly materializes an
approved image, the control plane resolves its immutable digest, and the
digest is recorded before launch.

OpenTUI uses `@opentui/react` with `@opentui/core` and React 19.2.0 from
TypeScript/TSX. The supported target is macOS arm64 with Bun 1.3.0 or later;
Node support requires 26.4.0 or later, ESM, and `--experimental-ffi`. React UI
code owns rendering and local interaction state only. Python retains policy,
PostgreSQL, process, workspace, approval, and executor ownership behind a
versioned stdio contract.

## Control-plane interface

The interface is the seam. The OpenTUI TUI, tests, and a later desktop adapter
must call the same operations:

```text
discover_profiles() -> list[DiscoveredExecutable]
connect_profile(profile_draft, operator_confirmation) -> AgentCliProfile
probe_profile(profile_id) -> AgentCliProfile
register_extension(manifest_path) -> ExtensionManifest
apply_extension(extension_id, profile_id, session_id) -> ExtensionApplication
launch_session(LaunchRequest, trusted_host_confirmation) -> ManagedSession
list_sessions() -> list[ManagedSession]
get_session(session_id) -> ManagedSession
cancel_session(session_id, reason) -> ManagedSession
submit_capability_request(session_id, request) -> CapabilityRequest
list_pending_approvals() -> list[CapabilityRequest]
decide_approval(request_id, decision, scoped_grant) -> CapabilityRequest
read_session_output(session_id, cursor) -> OutputPage
```

The control-plane implementation owns process groups, state transitions,
atomic persistence, output truncation, evidence, workspace cleanup, and
restart reconciliation behind this interface.

## Local persistence and evidence

PostgreSQL with the pgvector extension is the Phase 1 authoritative control
store. It runs natively on macOS and accepts only local Unix-socket connections
for the owner-controlled Odessus role; `listen_addresses` must not expose TCP.
The TUI fails closed with a clear unavailable state when the store or `vector`
extension is missing. It stores profile/extension metadata, session state, and
approval decisions; it never stores provider credential values.

Migrations create the `vector` extension and nullable vector fields for future
session-summary/extension retrieval. Phase 1 does not generate embeddings,
call an embedding provider, or use vector similarity for authorization. All
approval and policy queries use ordinary transactional PostgreSQL data.

Prompt text is never written to default evidence; evidence stores its digest.
Stdout/stderr are bounded, redacted using known session secrets where
applicable, and retained locally until the operator deletes the session. No
MVP data is uploaded.

Every managed session adds:

```json
{
  "execution_mode": "trusted_host",
  "isolation_mode": "trusted_host",
  "profile_id": "…",
  "profile_executable": "…",
  "network_enforcement": "none",
  "trusted_host_confirmation": true,
  "process_group": "…",
  "approval_requests": ["…"],
  "output_truncated": false
}
```

Events include `profile_discovered`, `profile_probed`, `profile_connected`,
`extension_registered`, `session_launch_requested`, `trusted_host_confirmed`,
`process_started`, `approval_requested`, `approval_approved` or
`approval_denied`, `process_cancelled`, `process_finished`, and
`cleanup_finished`.

## MVP acceptance criteria

1. `odessus tui` opens a local macOS TUI and does not bind a TCP/HTTP listener.
2. The TUI discovers known agent executable names on `PATH` and accepts a
   user-selected custom executable path without scanning arbitrary directories.
3. The control store uses native local PostgreSQL+pgvector through a Unix
   socket only; missing extension/store produces a named unavailable state.
4. The operator can choose, probe, and explicitly connect a Pi, OpenCode,
   Codex, Claude, or compatible profile. The UI distinguishes executable
   readiness from unverified provider authentication.
5. A trusted-host launch requires a connected profile, repository, prompt, and
   explicit trusted-host acknowledgement.
6. The TUI can run the existing bounded Wasmtime operation and records
   `isolation_mode: wasmtime` evidence.
7. The TUI can run a Docker native command only with an explicitly
   materialized digest-pinned image; evidence records `isolation_mode: docker`,
   the image digest, selected runtime, network enforcement, and cleanup result.
   A running OrbStack instance is preferred without changing global context.
8. A Docker `none` session has no network interface, while an allowlisted
   session has no direct external route and reaches only exact configured
   destinations through the internal proxy; both preserve the original
   checkout.
9. A session runs in a copied workspace, has visible state/output in the TUI,
   and can be cancelled without opening its terminal.
10. The original checkout hash is unchanged after success, failure, timeout,
   cancellation, and denied/expired approval.
11. A cooperative request names its requesting agent and justification in one
   central TUI queue; only the local operator can approve/deny it; it expires
   after five minutes by default.
12. The active session count is visible; at four sessions, another launch is
   refused rather than silently queued.
13. High-sensitivity, secret-injection, and non-`host_default` trusted-host
   launches are blocked before process creation with named reasons.
14. A local extension manifest can be registered and shown; an unsupported
    agent format cannot be applied silently or globally.
15. Restart reconciliation invalidates approvals and does not silently continue
    an untracked process.
16. Apple Silicon readiness distinguishes framework-capable from
    executor-available and never labels a container or host process as an
    Apple VM.
17. Unit tests and opt-in macOS integration tests using harmless fixture
    profile pass; the test never uses a real provider account.

## Deferred follow-on

The living roadmap owns all work deliberately excluded here, including global
extension promotion, provider-auth status probes, pgvector embedding adapters,
brokered capability tools, Docker egress enforcement, desktop UI,
cross-platform support, and retained Firecracker execution on a future genuine
Linux/KVM host.
