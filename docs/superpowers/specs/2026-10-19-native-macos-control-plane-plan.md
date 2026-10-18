# Odessus Native macOS Control Plane — Gap Review and Plan

**Date:** 2026-10-19
**Status:** Draft for operator review — no code yet
**Inputs:** current `master` (`7a12ad0`), T3 Code (`pingdotgg/t3code`, shallow clone 2026-10-19)
**Supersedes (if approved):** the "Desktop application — Deferred" roadmap row and the
"no SQLite control store" rule in `2026-08-27-trusted-host-control-plane-mvp.md`

## 1. What we have today (one paragraph)

`odessus` is a Python package with a strong *execution* layer — deterministic
policy (`policy.py`), Wasmtime (removal proposed in §4) / Docker+egress-proxy / Apple VM / Firecracker
executors, evidence writer, secrets store — and a thin *agent* layer:
`ControlPlane` copies the repo, renders a headless argv template
(`claude --print {prompt}`, `codex exec {prompt}`, …), runs it under
`HostProcessSupervisor`, and streams bounded stdout/stderr. The OpenTUI client
spawns `odessus stdio` as a child and polls it with request/response JSON
lines. `LocalRouter` asks LM Studio to pick one profile. PostgreSQL+pgvector is
the store.

The isolation work is genuinely good. The agent-supervision half is what has to
change before a GUI is worth building on top of it.

## 2. Loopholes in the current harness

Ordered by how much they block a T3-style product. File references are to the
current tree.

| # | Loophole | Where | Consequence |
| --- | --- | --- | --- |
| L1 | **The agent's work is thrown away.** `_complete_session` `rmtree`s the workspace copy; no diff, patch, or commit is captured. | `control_plane.py` `_complete_session` | A "completed" session produces nothing the operator can review, apply, or revert. |
| L2 | **Workspace is a full file copy, not a git worktree.** No branch, no base commit, no checkpoints. Success additionally requires re-hashing the *entire original repo*. | `workspace.py`, `control_plane.py` | Slow on big repos; editing your own checkout during a run marks the session FAILED (false failure); no diff base. |
| L3 | **One-shot headless launch.** `stdin=DEVNULL`, argv template, no structured protocol. | `profiles.py` `AGENT_LAUNCH_ARGV_TEMPLATES`, `host_process.py` | No follow-up turns, no interrupt/steer, no tool-call/plan/approval events, no resume. Also likely the agent can't edit at all in default headless modes (e.g. `claude --print` without a permission mode) — needs a per-CLI check. |
| L4 | **Approval queue has no producer.** Store can list/decide capability requests; nothing in `server/odessus` creates one, and the agent's own permission prompts are never bridged. | `control_store.py`, `stdio.py` | "Supervision" is cosmetic for agent actions — the operator cannot approve a command the agent wants to run. |
| L5 | **Prompt in argv.** | `render_launch_argv` | Visible to every local process via `ps`; bounded by `ARG_MAX`; only a digest is stored, so a run can't be replayed or resumed. |
| L6 | **Full environment inheritance.** `child_env = os.environ.copy()` on the trusted-host path; the secrets store/redaction is only wired into Docker. | `host_process.py` `start` | Every token in the daemon's env reaches every agent; nothing is redacted from trusted-host evidence. |
| L7 | **Control-plane lifetime = TUI lifetime.** Runtime sessions live in an in-process dict with daemon threads; `StdioAdapter.close()` cancels everything. | `control_plane.py`, `stdio.py` | Quit the UI → all agents die. `kill -9` → orphaned process groups and `running` rows that nothing reconciles. |
| L8 | **Pull-only, size-capped protocol.** Request/response only, 8 KiB output pages, 64 KiB response cap, client polls. | `stdio.py`, `tui/src/control-plane.ts` | Cannot stream tokens/tool events to a GUI; polling cost grows with session count. |
| L9 | **Evidence written at the end.** stdout/stderr go to evidence only after `wait()`; the live buffer is a 100 KB ring that evicts. | `control_plane.py`, `host_process.py` | A crash loses the run's output; long runs lose their beginning. |
| L10 | **Two parallel lifecycles.** `SessionRunner` (policy tiers + executors) and `ControlPlane` (trusted host) each own workspace, evidence, cleanup, and a concurrency cap (semaphore vs store reservation). | `session.py`, `control_plane.py` | A GUI has to integrate two models; sandboxed agent runs (agent inside Docker/Apple VM) have no path. |
| L11 | **Router ≠ orchestrator.** One 400-token call that picks a profile id; sees no repo context; produces no plan. | `router.py` | The "local model creates a plan first, then delegates" goal has no foundation yet. |
| L12 | **Heavy store for a light app.** PostgreSQL 17 + pgvector via Homebrew service is a hard prerequisite. | `control_store.py`, README | Every install/onboarding step for the mac app starts with "install and run Postgres". pgvector is not used yet. |
| L13 | **Repo hygiene.** `graphify-out/` cache is tracked. | git | Noise in diffs; not a blocker. |

## 3. What T3 Code does that we should take

T3 is a Node/Effect monorepo (server + web + Electron + mobile + relay). We
want its **server architecture**, not its footprint.

### Take

1. **Domain model** (`docs/orchestration-v2/core-graph-and-data-model.md`):
   `Project → Thread → Run → ExecutionNode tree`, with `ProviderSession` /
   `ProviderThread` as *refs* hanging off app-owned ids. A Run is one user turn;
   only the root node completes it. This replaces our flat `ManagedSession`.
2. **Event-sourced state with a sequence cursor.** Commands are serialized and
   decided without I/O; events + projections + command receipt commit in one
   transaction; clients read `snapshot@N` then stream events `> N`. Duplicate
   command ids return the same receipt (idempotent retries). Fixes L7/L8/L9.
3. **Effect outbox + worker.** Side effects (start provider turn, interrupt,
   respond to approval, capture checkpoint) are recorded intent, executed after
   commit, and their results fed back as events. On restart a recovery pass
   retires effects whose process is gone before admitting new work. Fixes L7.
4. **Native rich provider protocols behind adapters with capability flags**
   (`provider-capability-system.md`, `Adapters/*V2.ts`):
   - Codex → `codex app-server` (JSON-RPC: threads, turns, interrupt,
     provider-initiated approval requests, rollback).
   - Claude → stream-JSON in/out (`claude -p --input-format stream-json
     --output-format stream-json`) with a permission-prompt tool routed to us,
     or the Agent SDK.
   - Pi → RPC mode; Gemini/OpenCode/others → ACP where available.
   - Everything else → today's headless argv template as the weakest
     capability tier (`terminalStatusQuality: weak`, no approvals).
   Orchestration code branches on capabilities, never on provider names. Fixes L3/L4/L5.
5. **Permission modes** (`docs/user/permission-modes.md`): Supervised /
   Auto-accept edits / Full access per thread, mapped per adapter, with
   approvals surfacing inline in the conversation. Our deterministic policy
   sits *in front* of this: hard denials can't be approved away.
6. **Git worktree per thread + checkpoints as hidden git refs**
   (`checkpointing/CheckpointStore.ts`): capture the tree after every run
   without touching the user's branch; diff any two checkpoints; revert only
   if the provider can also roll back its conversation (otherwise refuse
   before touching files). Fixes L1/L2.
7. **App-owned MCP server for agents** (`orchestrator-mcp-server.md`): each
   provider session gets a short-lived, scoped bearer token for a local MCP
   endpoint exposing delegate-subtask / wait / ask-operator / request-capability.
   This is the real producer for our approval queue (L4) and the hook the
   orchestrator uses to delegate (L11).
8. **Plan artifacts**: a proposed plan is a first-class object; "implement
   plan" starts runs that carry `sourcePlanRef`.
9. **Context handoff on provider switch**: switching Claude → Codex mid-thread
   creates an explicit summary artifact, not a hidden prompt hack.
10. **Discipline rules** worth copying verbatim into our CONTEXT.md:
    setup never happens as a health-check side effect; kill only PIDs you
    spawned; capabilities describe what the provider *actually* does.

### Leave behind

Electron, web, mobile, relay/T3 Connect, Tailscale, multi-environment,
remote pairing/auth, 7 source-control hosts, PR settlement, Effect-TS, the
25-package monorepo. Single user, single Mac, one daemon, one native app.

## 4. Target architecture

```text
┌──────────────────────── Odessus.app (SwiftUI, macOS 15+) ────────────────────────┐
│ Sidebar: Projects ▸ Threads (status dots)  │  Thread timeline  │ Inspector:       │
│ Menu-bar extra: running runs + approvals   │  Composer         │ Plan/Diff/Term/  │
│ ⌘K command palette, notifications          │                   │ Evidence         │
│                     OdessusKit (Swift package: client, models, reducer)          │
└───────────────────────────────▲──────────────────────────────────────────────────┘
                                │ JSON-RPC 2.0 over Unix socket ~/.odessus/odessusd.sock
                                │ (0600, peer uid check), snapshot + subscribe(cursor)
┌───────────────────────────────┴───────────── odessusd (Python, launchd agent) ───┐
│ RPC layer ─► Command bus (serialized, receipts) ─► Event store + projections      │
│                                      │                         (SQLite WAL)       │
│                                      ▼                                            │
│ Effect worker ─► Provider adapters (codex app-server │ claude stream-json │ ACP │  │
│                  headless-template) ─► normalizer ─► events                       │
│              ─► Workspace service (git worktree, checkpoint refs, diff)           │
│              ─► Planner (LM Studio / any connected agent in plan mode)            │
│              ─► Odessus MCP endpoint (scoped tokens: delegate, ask, request-cap)  │
│ Deterministic policy ─► execution target: seatbelt │ docker │ apple_vm │ trusted │
│ Evidence writer (incremental) · secrets/env allowlist · recovery on start         │
└──────────────────────────────────────────────────────────────────────────────────┘
```

### Key decisions (recommended)

- **D1. Keep the control plane in Python as a daemon; Swift is a client.**
  The executors, policy, egress proxy, and Apple VM protocol already exist and
  are tested. Rewriting them in Swift buys nothing for the UI. The daemon runs
  as a launchd user agent (registered by the app via `SMAppService`) so runs
  survive closing the window. The TUI becomes a second client of the same RPC
  or is frozen.
- **D2. SQLite (WAL) is the control store; PostgreSQL becomes optional.**
  An event log + projections for one user is SQLite's sweet spot (T3 does the
  same). Keep the store behind the existing `_Store` protocol so the Postgres
  implementation can remain for pgvector later. *This reverses an explicit
  Phase 1 rule, so it needs your call.*
- **D3. One lifecycle.** Merge `SessionRunner` and `ControlPlane` into the
  Run/effect model: policy picks the execution target, the adapter runs the
  agent *inside* it. Trusted host is just the first target.
- **D4. Contract-first.** One `contracts/` directory of JSON Schema for every
  RPC method and event; generate Swift `Codable` and Python types from it, plus
  golden fixture tests on both sides (T3's `packages/contracts` equivalent).

### Execution targets after review (2026-10-19)

**Remove the Wasmtime tier.** It is *not* cloud-based: `wasmtime_executor.py`
runs in-process on the Mac through the `wasmtime` Python package. It was
removed for a different reason: its only operation is `inspect_file`, which
loads a file of at most 1 MB into Wasm memory and returns a byte-sum. No
coding-agent CLI can run inside it, and every read-only task `policy.decide`
sends to Tier 1 lands on this toy. It costs a dependency, a policy tier, CLI
`wasm probe`, two test files, and an `isolation_mode` value, and gives the
product nothing. Removal is a Phase 0 item:

- delete `wasmtime_executor.py`, `odessus wasm probe`, `tests/unit/test_wasmtime*.py`,
  and the `wasmtime` dependency;
- drop `BackendKind/IsolationMode.WASMTIME`. The new SQLite schema simply
  doesn't include it; old evidence JSON under `~/.odessus` stays readable as
  plain files;
- read-only/analysis steps (today's Tier 1) go to the targets below with a
  read-only mount and no network.

The targets that remain, from lightest to strongest:

| Target | What enforces it | Use |
| --- | --- | --- |
| `trusted_host` | nothing (labeled as such) | explicit opt-in only |
| **`seatbelt`** (new, proposed) | macOS Seatbelt profile via `sandbox-exec` around the agent CLI: writes only inside the thread worktree (+ the agent's own state dir), network only through the existing Go egress proxy | **new default for agent runs**. It's the same OS mechanism Codex CLI and Claude Code use for their macOS sandboxes, it's essentially free to start, and it's the real replacement for "lightweight isolation". Note that `sandbox-exec` is marked deprecated by Apple but still ships; treat that as a known risk and keep the Apple VM as the strong fallback. |
| `docker` (OrbStack) | container, `--network none` or allowlisted proxy | native toolchains, untrusted deps |
| `apple_virtualization` | per-session ARM64 Linux VM | high-sensitivity steps |
| `firecracker` | retained, deferred | future Linux/KVM host |

### Always-on (the real advantage of cloud) without the cloud

Cloud agents (Codex cloud, Cursor background agents, Devin) keep running while
your laptop sleeps. That's the advantage worth keeping. We can get it locally:

1. `odessusd` is a launchd user agent, so it doesn't depend on the app window.
2. While any run is active, the daemon holds an `IOPMAssertion`
   (prevent idle sleep, same effect as `caffeinate -i`) and releases it at
   settle. The menu-bar extra shows that it's holding one.
3. Run the daemon on an always-on Mac (the roadmap names your Apple Silicon Mac
   mini). Other devices connect later as **remote clients**, which is T3's
   model: execution stays where the workspace is, clients only send commands.
   This needs authenticated transport (Tailscale or SSH-forwarded socket) and is
   a post-MVP phase, not Phase 1.
4. Scheduled/queued runs (start a plan at 2 am, run the test suite nightly)
   are effects in the same outbox, so they survive restarts like everything else.

Cloud only wins outright for *elastic* parallelism (dozens of agents at once).
That stays out of scope; the deferred remote Firecracker path remains the hook
if it's ever needed.

## 5. The local-model orchestrator ("plan first")

Goal: a local model turns a request into a reviewed plan, then delegates steps
to coding agents, while deterministic code keeps authority.

```text
user goal ─► Planner (local LM, structured output) ─► Plan artifact (draft)
           ─► operator edits / approves in UI
           ─► each step → Run on a thread (own worktree or shared), agent per step
           ─► run ends: checkpoint + diff summary + acceptance check result
           ─► Planner reviews step result vs acceptance check → next / retry / ask
```

- **Plan schema** (strict JSON Schema, temperature 0, bounded steps):
  `steps[{id, title, instructions, acceptance_check, depends_on[],
  suggested_profile_id, sensitivity, needs_network, files_hint[]}]`.
  Validate exactly like `LocalRouter` does today: unknown profile ids,
  cycles, or >N steps → reject and retry once, then fall back to a single-step
  plan the operator can edit.
- **Planner input is bounded repo context**: `profile_repository()` output,
  top-level tree, README head, `git status`/recent log, the user goal. No
  full-repo stuffing into a small local model.
- **Authority split:** the planner suggests profile and sensitivity;
  `policy.decide` turns sensitivity/network into an execution target and can
  block. The planner never launches anything itself — it emits a plan, and
  approved steps become ordinary `thread.message.send` commands.
- **Pluggable planner.** Small local models are weak planners. Planner backend
  is a setting: LM Studio (default, private) or any connected agent run in its
  native plan mode (e.g. Claude plan permission mode) producing the same schema.
- **Typed routing decisions** (agent, sensitivity, network, difficulty,
  step pass/fail) move to a local decision model (Kev via `POST /v1/systemone`).
  The generative model only writes plan text. See
  `2026-10-19-decision-model-router.md`.
- **Delegation from inside a run** goes through the Odessus MCP endpoint
  (`odessus.delegate`, `odessus.ask_operator`, `odessus.request_capability`),
  so an agent asking for a sub-task or a capability lands as a child node /
  approval in the same graph.
- **Human gates are explicit settings:** approve plan (always, in v1), approve
  each step start (optional), auto-continue on passing acceptance check (off by
  default).

## 6. SwiftUI app (T3 layout, native)

- **Window:** `NavigationSplitView` — sidebar of projects → threads (status:
  idle / running / waiting-approval / failed), center timeline, trailing
  inspector.
- **Timeline:** user/assistant messages (Markdown), collapsible tool calls and
  command blocks, inline approval cards (Approve once / for session / Deny),
  plan cards with "Implement plan", run footer with checkpoint + diff stats.
- **Composer:** agent picker, model, permission mode, Plan ↔ Build toggle,
  execution target badge (Trusted host is shown in a warning color, always).
- **Inspector tabs:** Plan (step graph and status), Diff (per checkpoint,
  file list + unified diff), Terminal (raw PTY output via SwiftTerm), Evidence
  (decision.json, events, isolation label).
- **System integration:** menu-bar extra with active runs and pending
  approvals; `UserNotifications` for approvals and run completion; ⌘K palette;
  keyboard-first navigation.
- **State:** `@Observable` store per environment that loads a snapshot, applies
  events strictly in sequence order, and resubscribes from the last cursor on
  reconnect. Subscribe per thread so a sidebar doesn't pay for every thread's
  history (T3 rule).
- **Lightweight budget:** no WebView for the main UI; idle CPU ≈ 0; target
  < 150 MB RSS with 10 threads loaded.

## 7. Phased plan with acceptance checks

| Phase | Scope | Fixes | Acceptance check |
| --- | --- | --- | --- |
| **0. Decisions + hygiene** | Agree D1–D4; untrack `graphify-out/`; **remove the Wasmtime tier** (executor, CLI, tests, dependency, enum values; Tier 1 read-only work re-targeted); write `contracts/` skeleton; update CONTEXT.md glossary (Thread, Run, Node, Checkpoint, Plan). | L13 | This doc approved; glossary merged; `uv run pytest` green with no `wasmtime` import anywhere. |
| **1. Daemon + event store** | `odessusd` on a Unix socket; JSON-RPC with `snapshot` + `subscribe(cursor)`; SQLite event log, projections, command receipts; effect outbox + worker; startup recovery that marks orphaned runs `interrupted` and kills only recorded PGIDs; incremental evidence. Existing trusted-host launch re-expressed as a Run. | L7, L8, L9, L10 (start) | Kill the client mid-run → run continues; reconnect resumes from cursor with no gaps/dupes; `kill -9` daemon → restart reconciles every `running` row; duplicate command id returns same receipt. |
| **2. Worktrees + checkpoints** | Thread = git worktree on `odessus/<thread>` branch; checkpoint ref after each run (`refs/odessus/checkpoints/<thread>/<run>`); diff RPC; revert gated by adapter capability; drop full-repo rehash in favor of "original branch/HEAD unchanged". | L1, L2 | Agent edit is reviewable as a diff after the run; revert restores the tree; editing your main checkout during a run doesn't fail it. |
| **3. Rich adapters + approvals** | Adapter interface + capability flags; Claude stream-JSON and Codex app-server adapters with multi-turn, interrupt, approval bridging, permission modes; prompt over stdin/protocol, never argv; env allowlist + secret injection; **`seatbelt` target** (writes confined to the worktree, network only via the egress proxy) as the default for agent runs; headless template kept as weak tier. | L3, L4, L5, L6 | Send follow-up in same thread; interrupt mid-tool; a Supervised-mode command waits for operator approval and runs only after it; `ps` never shows the prompt; child env contains only allowlisted keys; under `seatbelt`, a write outside the worktree and a direct network connect both fail. |
| **4. SwiftUI MVP** | OdessusKit + app: sidebar, timeline, composer, approvals, diff inspector, menu-bar extra, notifications; launchd registration; sleep assertion while runs are active. | — | Full loop from the app: create thread → run Claude → approve a command → view diff → follow-up → revert. Idle CPU ~0. |
| **5. Planner + MCP** | Plan artifact + schema; LM Studio planner with validation/fallback; Plan inspector; "Implement plan" fan-out; Odessus MCP endpoint with scoped tokens (delegate / ask / request-capability). | L11, L4 (agent-initiated) | A goal produces an editable plan; approved steps run on chosen agents; a step's acceptance check result is fed back; an agent's `request_capability` call appears as an approval. |
| **7. Always-on remote clients** (post-MVP) | Daemon on an always-on Mac; authenticated remote transport (Tailscale / SSH-forwarded socket); scheduled runs. | — | A plan started from another device runs to completion on the host while the client is offline; reconnect replays from cursor. |
| **6. Sandboxed targets** | Run adapters inside Docker / Apple VM targets selected by policy (provider auth handled per target). | L10 (finish) | A high-sensitivity step runs Claude/Codex inside the Apple VM with evidence labeling `apple_virtualization`; unavailable target blocks, never downgrades. |

**Phase 2 and the new Phase 2b (codebase index)** are specified in
`2026-10-19-codebase-index-and-workflow.md`: a plan-scoped worktree,
checkpoint refs, leases, and a Cursor-style Merkle + content-addressed hybrid
index shared across worktrees.

Phases 1→2→3 are sequential (each builds on the store). Phase 4 can start
against fixture event streams once the Phase 1 contract is frozen.

## 8. Open questions for the operator

1. **Store:** accept SQLite as the control store (D2), keeping Postgres as an
   optional backend?
2. **Daemon language:** keep Python for `odessusd` (D1), or do you want the
   control plane itself in Swift?
3. **Planner default:** LM Studio only, or pluggable with "connected agent in
   plan mode" as an option from day one? Which local model do you plan to run?
4. **TUI:** keep it as a second client over the new RPC, or freeze it once the
   app reaches Phase 4?
5. **Worktree location:** inside the repo (`.odessus/worktrees/`) or under
   `~/.odessus/worktrees/`?

## 9. Things to verify before Phase 3 (not assumed here)

- Exact current flags for non-interactive, multi-turn, structured I/O and
  permission bridging in the installed `claude 2.1.269`, `codex 0.147.0`
  (`app-server`), `opencode 1.18.26`, `pi 0.85.1`, `gemini 0.46.0`, `agy 1.2.0`.
- Whether today's headless templates can write files at all under each CLI's
  default permission mode (relevant to L3).
