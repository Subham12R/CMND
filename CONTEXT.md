# Odessus Context

Direction: `docs/superpowers/specs/2026-10-19-odessus-unified-plan.md`.
Terms marked *(planned)* are defined by that plan but not implemented yet.

## Glossary

### Product and boundaries

- **Odessus** — the local supervision plane for the coding agents you already use, running with your own sign-ins on your Mac.
- **Daemon (`odessusd`)** *(planned)* — the launchd user agent that owns state, policy, worktrees, and agent processes. Today's equivalent is the in-process `ControlPlane` behind `odessus stdio`.
- **Control plane** — the operator-owned module that owns session state, profile state, approvals, evidence references, and durable state.
- **Client** — a presentation adapter over the control plane: the SwiftUI app *(planned)*, the TUI, or the `odessus` CLI. Clients contain no policy.
- **TUI** — the local terminal client. It is the Phase 1 operator surface and is frozen once the app reaches Phase 4.
- **Contracts** — the JSON Schema files in `contracts/` that define everything crossing the daemon/client boundary.
- **Operator command** *(planned)* — an RPC method that needs proof from the operator key held by the signed app (approve, accept, revert, land, connect profile, change policy, promote router). Agents can never call one.

### Work model *(planned)*

- **Project** — a repository on disk.
- **Plan** — a goal broken into steps. It owns one local git worktree and one branch `odessus/<slug>`. A plain chat is an implicit one-step plan.
- **Step** — one unit of work with instructions, a deterministic acceptance check where possible, dependencies, a file set, and a sensitivity at or above the floor.
- **Thread** — the conversation that executes a step on one agent.
- **Run** — one user/agent turn on a thread. Only its root execution node completes it, and it ends with a checkpoint.
- **Execution node** — a unit of work inside a run: root turn, tool call, approval, or sub-agent.
- **Checkpoint** — a daemon-made snapshot commit under `refs/odessus/cp/…`, never on a branch. Secrets and ignored files are excluded.
- **Accept / revert** — accepting a step advances the plan branch; reverting a step resets to its predecessor and marks later steps stale.
- **Land** — the end of a plan. Odessus always asks: Raise PR, Merge into local main (clean checkout only), Keep branch, or Discard.

### Agents

- **Agent CLI profile** — an operator-selected reference to an installed, locally signed-in agent executable (Claude, Codex, agy, Pi, OpenCode, Gemini, …). It holds metadata and launch arguments, never provider credentials.
- **Adapter** *(planned)* — the per-agent driver that speaks the agent's own protocol (Claude stream-JSON, Codex app-server, agy stream-JSON, …) and declares a capability record and a sandbox manifest.
- **Weak tier** — an agent driven only through a one-shot headless template: one prompt per run, no approvals.
- **Managed session** — today's single Odessus-owned execution lifecycle with a copied workspace, durable state, evidence, and cancellation ownership. It is replaced by plans, threads, and runs.

### Execution and isolation

- **Execution target** — where an agent runs: `seatbelt` (default, *planned*), `seatbelt_strict` for high sensitivity (*planned*), or `trusted_host` (explicit opt-in). Agents never run in Docker or VMs, because subscription logins exist only on the host.
- **Seatbelt** *(planned)* — the generated macOS sandbox profile around an agent: writes only to the worktree and the agent's own state, network only through the per-session egress proxy, git metadata read-only.
- **Trusted-host session** — a session running with the operator's ordinary macOS permissions. It is not an isolated executor.
- **Deferred backends** — Docker (OrbStack-first) and the Apple Virtualization.framework VM. Their code is kept, but `odessus run` routes to them only with `--enable-deferred-backends` or `ODESSUS_ENABLE_DEFERRED_BACKENDS=1`. Later they may run one-off untrusted *commands*, never agents. Firecracker is deferred too.
- **Isolation mode** — the evidence label naming what actually enforced a run: `seatbelt`, `seatbelt_strict`, `trusted_host`, `docker`, `apple_virtualization`, `hyperv`, `wsl2`, or retained `firecracker`. The Wasmtime tier was removed in Phase 0.
- **Container runtime** — the Docker-compatible daemon selected without changing global context. A running OrbStack instance has priority; Docker Desktop or another compatible daemon is fallback.
- **Sensitivity floor** *(planned)* — `max(operator setting, repo signals, step declaration)`. Models may raise sensitivity above it, never lower it.

### Approvals and policy

- **Capability request** — a typed, expiring request from a session for an Odessus-mediated action.
- **Approval grant** — an operator decision bound to one capability request, session, scope, and expiry.
- **Policy** — deterministic code that picks the execution target and can block. Models only advise it.

### Models

- **Planner** *(planned)* — the generative model that drafts plan text: a connected agent in plan mode by default, or an LM Studio model.
- **Router** — today an LM Studio call that picks a profile; *(planned)* Kev, a decision model served on MLX through mlx-lm, that answers typed routing questions with calibrated probabilities.

### Storage

- **Control store** — today PostgreSQL with pgvector over a Unix socket. *(planned)* `~/.odessus/control.sqlite` (events, projections, receipts, outbox), with Postgres optional.
- **Codebase index** *(planned)* — `~/.odessus/index.sqlite`: Merkle views built from git blob ids, tree-sitter chunks, embeddings, FTS5, and symbols, queried only within the caller's view. It never informs policy.
- **Extension** — a local, versioned skill or MCP manifest registered with Odessus for a compatible agent profile. Global promotion is not an MVP capability.
