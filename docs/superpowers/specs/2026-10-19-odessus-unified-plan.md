# Odessus Unified Plan — Native macOS Control Plane for Coding Agents

**Date:** 2026-10-19
**Status:** Draft for operator review — no code yet
**Host:** Apple M5, 24 GB, macOS 27.0.1
**Inputs:** `master` @ `7a12ad0`; T3 Code (`pingdotgg/t3code`); Cursor indexing posts; decision-model benchmarks (sources at the end)
**Replaces:** `2026-10-19-native-macos-control-plane-plan.md`, `2026-10-19-codebase-index-and-workflow.md`, `2026-10-19-decision-model-router.md` (all three remain in git history)
**Supersedes, if approved:** the "Desktop application — Deferred" roadmap row, the "no SQLite control store" rule in `2026-08-27-trusted-host-control-plane-mvp.md`, and the Wasmtime/Tier-2 wording in `docs/AGENTS.md`

---

## 0. One-paragraph summary

Odessus becomes a **local daemon (`odessusd`, Python)** that owns plans,
threads, runs, worktrees, checkpoints, a codebase index, and sandboxed agent
processes. A **SwiftUI app** is a thin client over a Unix-socket RPC, laid out
like T3 Code. A **generative model writes plans**; a **local decision model
(Kev on MLX via mlx-lm) makes typed routing decisions**. **Deterministic
policy and the OS sandbox hold all authority**; models only advise.

**Odessus never runs agents in its own VMs.** It launches the agent CLIs you
already have installed and signed in (Claude Code, Codex, Antigravity `agy`,
Cursor `cursor-agent`, OpenCode, Pi, Gemini) with *your* subscriptions,
drives them through their own protocols, and shows their conversations
natively in the app. Each agent runs inside a **Seatbelt sandbox** on your Mac,
confined to a **local git worktree**. Sandbox enforcement and sensitivity
checks are always on. Docker and the Apple VM are retained but deferred, and
the Wasmtime tier is removed. Before anything leaves the machine, Odessus asks
whether to **raise a PR** or **merge into your local main branch**.

---

## 1. Where we are

The execution layer is strong: deterministic `policy.py`, Docker with an
allowlisted egress proxy, the Apple VM helper and guest agent, evidence, and
secrets. The agent layer is thin: copy the repo, run `claude --print {prompt}`,
stream bounded bytes, delete the copy. The TUI spawns `odessus stdio` and polls
it. `LocalRouter` asks LM Studio for one profile id. PostgreSQL is mandatory.

### 1.1 Loopholes in the current harness

| # | Loophole | Where | Consequence |
| --- | --- | --- | --- |
| H1 | The agent's work is thrown away: the workspace copy is `rmtree`'d with no diff captured | `control_plane.py` `_complete_session` | Nothing to review, apply, or revert |
| H2 | The workspace is a full copy, not a git worktree; success requires re-hashing the whole original repo | `workspace.py` | Slow; editing your own checkout fails the run; no diff base |
| H3 | One-shot headless launch, `stdin=DEVNULL` | `profiles.py`, `host_process.py` | No follow-ups, interrupt, tool/approval events, or resume; may not be able to edit at all |
| H4 | The approval queue has no producer; provider approvals aren't bridged | `control_store.py`, `stdio.py` | Supervision is cosmetic |
| H5 | Prompt passed in argv | `render_launch_argv` | Visible in `ps`; `ARG_MAX`; not replayable |
| H6 | Full env inheritance on the trusted host | `host_process.py` | Every token reaches every agent |
| H7 | Control-plane lifetime = TUI lifetime | `control_plane.py`, `stdio.py` | Quit UI → agents die; `kill -9` → orphans |
| H8 | Pull-only, 64 KiB-capped protocol | `stdio.py` | Can't stream to a GUI |
| H9 | Evidence written only at the end; 100 KB ring buffer | `control_plane.py`, `host_process.py` | Crash loses output |
| H10 | Two lifecycles (`SessionRunner` vs `ControlPlane`) | `session.py`, `control_plane.py` | No path for sandboxed agent runs |
| H11 | Router only picks a profile; no plan | `router.py` | No "plan first" foundation |
| H12 | Mandatory PostgreSQL | `control_store.py` | Heavy onboarding; pgvector unused |
| H13 | Wasmtime tier is a 1 MB byte-sum toy (local, not cloud) | `wasmtime_executor.py`, `policy.py` Tier 1 | Dependency, tier, and enum for no product value |
| H14 | Secrets live in plaintext `~/.odessus/secrets.env` | `secrets.py` | Readable by any same-user process |
| H15 | `graphify-out/` tracked; `docs/AGENTS.md` describes Wasmtime/Firecracker tiers | git, docs | Noise; stale public contract |

### 1.2 Loopholes found in the first draft of this plan, and their fixes

| # | Draft loophole | Fixed in |
| --- | --- | --- |
| P1 | Same-uid agents could call the daemon socket and approve themselves | §4.3 operator capability |
| P2 | Model-chosen sensitivity could lower isolation | §7.3 sensitivity floor |
| P3 | The MCP token is readable by agent subprocesses; no delegation limits | §4.4 MCP bridge |
| P4 | Checkpoints and index could capture `.env`/secrets | §5.4, §6.5 |
| P5 | Plaintext secrets file | §4.5 Keychain |
| P6 | Seatbelt default under-specified (provider egress, credentials, nested sandbox) | §3.2 |
| P7 | Subscriptions (Keychain OAuth) don't work inside Docker/VM | §3.3 |
| P8 | No memory budget; three model servers | §7.5 model host |
| P9 | Indexer and event log share one SQLite writer | §4.2 two databases |
| P10 | Thread vs Plan ownership of the worktree contradicted | §2 domain model |
| P11 | Phase order and docs inconsistent | §9 single phase table |
| P12 | Disjoint `files_hint` ≠ safe parallelism | §5.3 integration gate |
| P13 | Reverting a middle step strands later steps | §5.2 rule 6 |
| P14 | Landing could touch a dirty main checkout | §5.2 rule 7 |
| P15 | Removing the repo hash removed trusted-host write detection | §3.1 main-checkout guard |
| P16 | Kev could override failed tests | §7.2 deterministic first |
| P17 | No resource scheduler | §4.6 |
| P18 | Training labels biased; off-box training leaks repo text | §7.6 |

---

## 2. Domain model (one vocabulary)

Adapted from T3's orchestration v2, reduced to what a single-user Mac needs.

```text
Project            a repository on disk
└─ Plan            goal + steps; OWNS the worktree and branch odessus/<plan-slug>
   └─ Step         one unit of work; has acceptance_check, depends_on, file set
      └─ Thread    the conversation that executes the step (one provider thread at a time)
         └─ Run    one user/agent turn; ends with a Checkpoint
            └─ ExecutionNode tree   root turn, tools, approvals, sub-agents
```

- **Every thread belongs to a plan.** A plain chat ("just fix this") creates
  an implicit one-step plan. There's a single code path and no special case.
- **The worktree belongs to the plan**, not to the thread. Sequential steps
  share it; parallel steps and best-of-N attempts get **sibling worktrees** from
  the same base checkpoint (§5.3).
- **App ids are primary; provider ids are refs.** A thread can switch
  providers. The switch creates an explicit context-handoff artifact (T3
  rule).
- **Only the root node completes a run.** Sub-agent completion never closes the
  parent.

---

## 3. Execution targets

Policy picks one target per step. The agent adapter runs *inside* it. One
lifecycle (fixes H10).

| Target | Enforced by | Use | Default? |
| --- | --- | --- | --- |
| `seatbelt` | macOS Seatbelt profile (`sandbox-exec`) | **every agent run**, on your own signed-in CLIs | **Yes** |
| `seatbelt_strict` | same, plus: network limited to the provider's API hosts, no extra allowlist, Supervised permission mode forced | high-sensitivity steps | policy-selected |
| `trusted_host` | nothing | explicit, per-launch opt-in; always shown as a warning | No |
| `docker` (OrbStack) | container | **retained, deferred**: later, only for one-off untrusted *commands* an agent asks for via `request_capability` (e.g. installing an unknown package), never for the agent itself | — |
| `apple_virtualization` | per-session ARM64 Linux VM | **retained, deferred** (same as Docker) | — |
| `firecracker` | retained, deferred | future Linux/KVM host | — |
| ~~`wasmtime`~~ | removed (H13) | — | — |

**Why no virtualization for agents.** Your agents authenticate with your
subscriptions through the macOS Keychain and their own state directories.
Inside a Linux VM or container those logins don't exist, so you'd have to
switch to API keys. Running agents on the host under Seatbelt keeps every
subscription working, and it's what makes Antigravity, Cursor, and the rest
usable. **The one correction:** "we don't run them in our VMs" doesn't mean
"they don't need a sandbox". The agent still runs shell commands on your Mac,
so Seatbelt is the boundary that stops it writing outside the worktree,
reading `~/.ssh`, or reaching arbitrary hosts. That is why sandboxing stays
mandatory.

### 3.1 Main-checkout guard (fixes P15)

Every target except `trusted_host` mounts or permits **only** the plan
worktree. For `trusted_host`, the daemon records the main checkout's `HEAD`
and `git status --porcelain` digest before the run and watches the main
checkout with FSEvents during it. Any write there is recorded as a policy
violation event, and the run ends `needs_review`, not `completed`.

### 3.2 Seatbelt profile (fixes P6)

A generated, per-run profile. It is deny-default, then allows:

- **File writes:** the plan worktree, a per-run `$TMPDIR`, and the provider's
  own state directory (e.g. `~/.claude`, `~/.codex`), declared per adapter.
- **File reads:** the worktree, toolchains (`/usr`, `/opt/homebrew`, language
  runtimes), and the provider state directory. **Denied:** `~/.ssh`,
  `~/.odessus`, other repos, and the daemon socket.
- **Network:** outbound only to the local egress proxy. The proxy allowlist
  is the provider's API hosts (declared per adapter, e.g. the Anthropic or
  OpenAI endpoints) plus the step's approved extra hosts.
- **Mach/Keychain:** the `mach-lookup` services needed for the provider's
  Keychain credential read, declared per adapter.
- **Nested sandboxes:** Codex and Claude apply their own Seatbelt sandbox, and
  nesting may fail. Each adapter declares `ownSandbox: disable | compatible`.
  When disabled, our profile is the only boundary, and the adapter sets the
  provider's sandbox option to "none" *inside* ours. **This must be verified
  per CLI before Phase 3 ships** (§11).
- **Risk:** Apple marks `sandbox-exec` deprecated but still ships it. If it
  breaks, policy blocks agent runs and says why; it never falls back to
  `trusted_host` silently (you can still opt in explicitly).

### 3.3 Provider credentials per target (fixes P7)

- Agents always use **their own sign-in** (Keychain or their state
  directory), read in place. Odessus never copies, stores, or proxies provider
  credentials.
- Each adapter declares the state directories, Keychain/mach services, and API
  hosts its CLI needs, and the Seatbelt profile allows exactly those.
- Agents are reached through their **CLIs/SDKs**, not their IDEs. The Cursor
  and Antigravity GUI apps can't be embedded; `cursor-agent` and `agy` can.
  T3 Code already has adapters for both.
- **What "embedding their chats" means:** Odessus starts the CLI, speaks its
  protocol, and turns its events into our timeline. The provider keeps its own
  transcript too (e.g. Claude's local session files), so a session can later be
  resumed in the provider's own UI. Importing *existing* provider sessions into
  Odessus is a later, optional feature.
- If Docker/VM targets are revived later, they get API keys only, and only for
  commands, never for agents.

---

## 4. Daemon, store, protocol, security

### 4.1 Process model

- `odessusd` is a launchd user agent registered by the app (`SMAppService`).
  Runs survive closing the window (fixes H7).
- Supervises child processes by recorded PID/PGID only. Startup recovery
  marks orphaned runs `interrupted`, kills only recorded process groups, and
  retires outbox effects tied to dead processes before admitting new work.
- While a run is active it holds an `IOPMAssertion` (prevent idle sleep) and
  shows that in the menu bar. That gives the always-on benefit of cloud agents
  without the cloud.

### 4.2 Storage (fixes H12, P9)

- `~/.odessus/control.sqlite` (WAL): event log with monotonic `sequence`,
  projections, command receipts, effect outbox. One writer: the command bus.
- `~/.odessus/index.sqlite` (WAL): codebase index (§6). Its own writer, so
  indexing bursts never block command commits.
- PostgreSQL stays as an optional backend behind the existing `_Store`
  protocol. It is no longer required.

### 4.3 RPC and the operator capability (fixes H8, P1)

- JSON-RPC 2.0 over `~/.odessus/odessusd.sock` (0600, peer uid check):
  `snapshot` + `subscribe(cursor)`. Commands are serialized and decided without
  I/O; events, projections, and the receipt commit in one transaction;
  duplicate command ids return the same receipt.
- **Same-uid isn't enough.** Agents run as you. Methods are split:
  - *read / ordinary commands*: any authenticated client;
  - *operator commands* (approve, grant capability, land, change policy,
    connect profile, promote router checkpoint): the request must carry a
    per-launch HMAC proof from an **operator key stored in the Keychain with
    access restricted to the signed Odessus.app** (and the TUI's binary if it
    stays). An agent process can't read that item.
- The Seatbelt profile also denies the socket path to agents.

### 4.4 Odessus MCP bridge for agents (fixes H4, P3)

- Agents reach Odessus through a **stdio MCP shim** (`odessus-mcp`) the adapter
  launches for them, not an HTTP port. The shim holds a session-scoped token
  in memory. It is passed over an inherited file descriptor, never through an
  env var the agent's subprocesses could read.
- Tools: `search_code`, `find_symbol`, `ask_operator`, `request_capability`,
  `delegate`, `wait`.
- **Limits per session:** delegation depth ≤ 2, ≤ N child runs per step,
  ≤ M pending approvals; token and time budgets. Exceeding a limit returns a
  typed refusal and records an event.
- `request_capability` creates a typed, expiring approval. Only an operator
  command (§4.3) can grant it.

### 4.5 Secrets (fixes H6, H14, P5)

- Secrets move to the macOS Keychain (one service per key). The plaintext
  file is imported once, then deleted with your confirmation.
- Child env = an explicit allowlist per adapter + injected secrets. No
  `os.environ.copy()`.
- Prompts go over the provider protocol or stdin, never argv (fixes H5).
- The evidence writer redacts every injected value on every target.

### 4.6 Resource scheduler (fixes P17)

One admission queue for runs, parallel steps, best-of-N attempts, the
indexer, and model loads. Budgets: max concurrent agent runs (default 3), max
resident local models (§7.5), and a memory ceiling from host RAM. Runs over
budget queue in plan order and are never dropped.

### 4.7 Contract

`contracts/` holds JSON Schema for every RPC method and event. Swift `Codable`
and Python types are generated from it, with golden fixture tests on both
sides. `docs/AGENTS.md` is rewritten from it, and the `odessus run` CLI becomes
a thin RPC client of the same contract (fixes H15).

---

## 5. Workflow: plan-scoped worktrees and checkpoints

### 5.1 Compared with how other tools do it

| Model | Used by | Where it breaks |
| --- | --- | --- |
| In place on your branch | Claude Code / Codex CLI default, Aider | one agent at a time; edits mix with yours |
| Branch per task, same checkout | manual | serial; switching branches under an agent is unsafe |
| Worktree + branch per agent/task | Claude Code `--worktree`, Cursor `/worktree` `/best-of-n` `/apply-worktree`, Conductor, T3 Code | branch sprawl; per-worktree setup; port collisions; conflicts found at merge; cleanup heuristics |
| Cloud sandbox + PR | Codex cloud, Cursor background agents, Devin | remote credentials, latency, cost; not local-first |
| Odessus today | — | copy then delete; no output (H1) |

### 5.2 Rules

```text
Goal ─► PLAN (draft → approved) ─► STEP ─► RUN … RUN ─► review ─► accept ─► LAND ─► settle
                                          (each run = checkpoint)          apply | PR | discard
```

You do three things: **Plan**, **Run/approve**, **Land**.

1. **One worktree and one branch per plan**: `odessus/<plan-slug>` from a
   recorded base commit, under `~/.odessus/worktrees/<repo-id>/<plan-slug>`
   (outside the repo, so watchers, test runners, and IDEs don't see nested
   checkouts).
2. **Runs are checkpoints, not commits.** After each run, a snapshot commit is
   stored at `refs/odessus/cp/<plan>/<step>/<run>`, not on any branch.
3. **Accepting a step** fast-forwards the plan branch to that checkpoint with
   one commit per step.
4. **Sequential by default.** Each step starts from the last accepted
   checkpoint.
5. **Best-of-N = one step, N attempts**, each in a sibling worktree. You pick
   one; the losers are discarded. No branches are created.
6. **Revert cascades explicitly (fixes P13).** Reverting step *k* resets the
   plan worktree to checkpoint *k−1*. Every accepted step after *k* is marked
   `stale`, and the UI offers "re-run stale steps" or "discard". Provider
   conversations that can't roll back are restarted with a handoff summary.
   Nothing is silently kept on top of reverted code.
7. **Landing always asks first, and never touches a dirty checkout
   (fixes P14).** When a plan is done, Odessus first brings it up to date in
   the plan worktree: it merges your current local `main` into
   `odessus/<plan>` there, lets an agent resolve any conflicts, and re-runs the
   acceptance checks. Your main checkout stays untouched during all of this.
   Then it asks:
   - **Raise PR**: push `odessus/<plan>` and open a PR. This is the only path
     that sends anything off the machine, and it needs this explicit choice.
   - **Merge into local main**: fast-forward your local `main` to the plan
     branch. Allowed only if your main checkout is clean and on `main`;
     otherwise Odessus refuses, says why, and leaves the branch for you. It
     never stashes or resets your work.
   - **Keep branch** (decide later) or **Discard** (drop worktree, branch, and
     refs).
   Nothing is pushed without this prompt, and each choice is an operator
   command with evidence.
8. **Cleanup by leases.** A worktree is held while any run, unlanded accepted
   step, or open PR needs it. Settle removes unleased worktrees and prunes
   their checkpoint refs.

### 5.3 Parallel steps (fixes P12)

Two steps run in parallel only if (a) they don't depend on each other,
(b) their index-resolved file sets are disjoint, **and** (c) neither touches
shared hot files (lockfiles, manifests, generated code, declared per repo in
`.odessus/worktree.toml`). Each runs in a sibling worktree. Accepted results
are replayed onto the plan worktree in plan order with a 3-way merge. **The
step's acceptance check is then re-run on the integrated tree.** A merge
conflict or a failing integrated check sends the step back to `review`.
Parallelism is **off by default in v1** and enabled once the gate is proven.

### 5.4 Checkpoint hygiene (fixes P4)

- Snapshots use a temporary git index built from tracked files plus
  untracked files **not** matched by `.gitignore`, `.odessusignore`, or the
  secret patterns (`.env*`, `*.pem`, `id_*`, key-like content scan).
- Checkpoint refs live under `refs/odessus/`. They're never pushed (Land pushes
  only the plan branch) and are pruned at settle.

### 5.5 Cheap worktrees on macOS

- `.odessus/worktree.toml`: setup commands, hot files, an env-file allowlist
  (values from Keychain), and ports. Setup runs as a recorded effect.
- APFS `clonefile` (`cp -c`) for heavy ignored directories (`node_modules`,
  `.venv`, build caches), so they aren't reinstalled.
- Ports derived from the worktree path, so parallel dev servers don't collide.

---

## 6. Codebase index (Cursor-style, local)

### 6.1 Why not the graphify graph

graphify is a knowledge graph (1,476 nodes, 4,745 edges, 29% LLM-inferred at
0.51 average confidence). It needs whole-corpus rebuilds, has one global view,
and has no exact line ranges. Keep it as a developer tool and untrack
`graphify-out/`.

### 6.2 What Cursor does

A Merkle tree (file hash → folder hash → root) finds what changed. Changed
files are split into AST chunks and embedded asynchronously, with embeddings
cached by chunk content. New clones are seeded from a similar index
(simhash), and hits the client can't prove it has are dropped. Results are
paths and line ranges, and the code is read locally. Semantic search plus grep
works best together.

### 6.3 Our design

```text
Merkle views (root per worktree state & per checkpoint; leaf = path, git blob id)
        │ blob id (shared across all worktrees)
blob → AST chunks (tree-sitter; fallback line windows)
        │ chunk_id = H(text, lang, chunker_version)
 ┌──────────────┬──────────────────┬───────────────┐
 vectors         FTS5 trigram        symbols (defs/refs,
 (sqlite-vec,    + live ripgrep      deterministic)
 per model id)
```

- **Views come from git:** clean tracked files use git's blob ids
  (`git ls-tree -r`), so a new worktree or checkpoint view costs nothing to
  hash. Only dirty or untracked files are hashed.
- **Shared blobs replace Cursor's reuse trick:** a new worktree shares about
  100% of its base's blobs, so it's searchable immediately. Only files the
  agent changes are re-chunked and re-embedded.
- **Query:** embed → kNN, plus trigram/ripgrep, plus exact symbols → merge and
  rerank → **keep only hits whose blob is in the caller's view** → read lines
  from disk. A thread never sees another plan's unlanded code.
- **Sync:** FSEvents per active worktree, debounced. Indexing runs as a
  low-priority scheduler job (§4.6), files the agent touched most recently
  first. Readiness is reported honestly: lexical results work right away and
  are labeled lexical-only until semantic coverage reaches its threshold.
- **Never authoritative:** index results never feed `policy.decide`.

### 6.4 Consumers

The planner (retrieval-grounded context under a token budget), agents (MCP
`search_code`, `find_symbol`), parallel-step file sets (§5.3), and ⌘K code
search in the app.

### 6.5 Exclusions (fixes P4)

The same secret patterns as §5.4, plus binaries, generated and vendored
directories, files over a size cap, and `.odessusignore`. Excluded files are
never chunked, embedded, or returned.

---

## 7. Planner and router

### 7.1 Split of roles

| Job | Who |
| --- | --- |
| Write the plan (steps, instructions, acceptance checks) | **Generative**: LM Studio model, or a connected agent in its plan mode (pluggable) |
| Typed decisions (agent, sensitivity floor-raise, network, writes code, difficulty, parallel-safe, unclear-result triage) | **Decision model**: Kev via `POST /v1/systemone` |
| Authority (target, block, approvals) | **Deterministic policy + operator** |

### 7.2 Step results: deterministic first (fixes P16)

A step passes when its acceptance check is deterministic (a command whose
exit code is 0, run in the step's target) and that check passes. Kev's
`step_passed` is used **only** when the check is non-executable (e.g.
"docs read clearly") or the result is ambiguous. A failing test can't be
overridden by a model.

### 7.3 Sensitivity floor (fixes P2)

`floor = max(operator setting, repo profile signals, step declarations)`.
Models may **raise** sensitivity above the floor, never lower it. The planner
and router read repo text, so assume a hostile README can steer them, and
design so steering can only make execution stricter.

### 7.4 Plan validation

Strict JSON Schema, temperature 0, at most N steps, no cycles, known profile
ids only. On failure, retry once, then fall back to a single editable step.
Plans are always operator-approved in v1.

### 7.5 Model host and memory budget (fixes P8)

One daemon-managed model host with **at most one resident model of each
role**, loaded lazily and unloaded after idle (LRU). Target budget on 24 GB:

| Role | Model | Approx. resident |
| --- | --- | --- |
| Router | Kev-4B on MLX (via mlx-lm) → Kev-0.8B once fine-tuned | ~8 GB → ~2 GB |
| Embeddings | a small code embedding model (to be picked) | ≤ 1 GB |
| Planner | LM Studio model **or** a connected agent in plan mode | 0 GB when an agent plans |

The scheduler won't load a model that would push the host past its memory
ceiling. Instead it waits, or plans with a connected agent. Health checks
never download or load models.

### 7.6 Decision-model choice (benchmarks; none measured on this Mac yet)

| Model | Local on M5 24 GB | Evidence | Trainable |
| --- | --- | --- | --- |
| Jev (TypeSafe) | No, hosted, closed | reference; Kev held-out index 54.0; 524 ms median | No |
| Clef 27B / Clef-flash 9B (Cloudflare) | No / marginal; no MLX path documented | strong classification (BANKING77 94.2 / 90.93), Clef-flash weak at out-of-scope (CLINC150+OOS 66.77) | Not practical here |
| **Kev-4B** | **Yes (MLX)** | new-source acc 0.817–0.838; **M5: 721 ms / 5 questions, 136 ms cached** | **Yes** (`kev.train --init_from`) |
| Kev-0.8B | Yes | new-source 0.648–0.697; trained-source ~0.83 | Yes, cheap |
| laya-mlx | Yes, ~0.9 GB, 13 ms (M3 Max) | near-chance zero-shot; 512-token English context | GPU recipe |
| Strands Decider 2B | Yes, ~153 ms (M3) | JevBench 0.723 | Yes |

**Runtime: Kev on MLX through mlx-lm.** Kev's server (`kev.serve`, extras
`serve`/`mlx`) runs on mlx-lm (`>=0.31.3,<0.32`) on Apple Silicon. Two
caveats:

1. Kev answers through its own pointer head on top of the Qwen3.5 base plus a
   LoRA adapter. That's why it returns typed probabilities instead of text,
   and why plain `mlx_lm.server` (an OpenAI-style chat server) **can't** serve
   it. We run Kev's server, which uses mlx-lm underneath.
2. Kev still installs `torch`, `transformers`, and `peft` as core
   dependencies, and needs Python 3.12–3.13 (Odessus allows ≥ 3.11). So it
   runs as a **separate uv environment and child process** on 127.0.0.1,
   supervised by the daemon. A later slim option is a small Odessus-owned
   loader: mlx-lm loads base + adapter, and we reimplement only the pointer-head
   readout, which drops torch. That's worth doing only if the bake-off picks
   Kev.

**Recommendation:** start with Kev-4B; fine-tune toward Kev-0.8B; laya-mlx only
as an optional yes/no pre-gate if latency is a measured problem; cloud decision
models only as an explicit opt-in.

**Bake-off before committing:** about 150 hand-labeled routing steps from
this repo. Candidates: current LM Studio router (baseline), Kev-0.8B, Kev-4B,
and laya-mlx on the yes/no questions only. Pass bars: agent accuracy ≥ 0.80
and ≥ baseline; better calibration than baseline; p50 ≤ 300 ms warm;
≤ 6 GB for the router while 2 agents run; low confidence on "no agent fits".
This requires model downloads, so it waits for your go-ahead.

### 7.7 Training flywheel (fixes P18)

- **Labels:** only explicit operator choices (override, reject with reason,
  sensitivity raise), deterministic outcomes (check pass/fail, policy block,
  network denial), and periodic **blind review samples** where you label
  without seeing the model's pick. Silently accepting a default is **not** a
  positive label.
- Difficulty is labeled separately from agent choice, so a hard task doesn't
  count as a bad pick.
- **Training data stays local by default.** Off-box training requires an
  explicit opt-in and exports **scrubbed** states (paths and identifiers
  hashed, code excerpts removed).
- Promote a checkpoint only if it beats the current one on a held-out set
  (accuracy and Brier). Promotion is an operator command and reversible.

---

## 8. SwiftUI app (T3 layout, native)

- `NavigationSplitView`: sidebar **Projects ▸ Plans ▸ Threads** with status
  (idle / running / waiting / stale / failed), a center timeline, and a
  trailing inspector.
- **Timeline:** Markdown messages, collapsible tool calls and command blocks,
  inline approval cards (once / this session / deny), plan cards ("Approve
  plan", "Run step"), and a run footer with checkpoint + diff stats.
- **Composer:** agent, model, permission mode, Plan ↔ Build toggle, and an
  execution-target badge. `trusted_host` is always shown in warning color with
  a per-launch confirmation.
- **Inspector:** Plan (step graph, stale markers), Diff (per checkpoint),
  Terminal (SwiftTerm), Evidence (decision, policy, isolation label, router
  probabilities).
- **System:** menu-bar extra (active runs, approvals, sleep assertion),
  notifications, ⌘K for commands and code search.
- **State:** `@Observable` store, snapshot + in-order events, resubscribe
  from cursor, per-thread subscriptions.
- **Operator key** (§4.3) lives in the app's Keychain item.
- **Budget:** no WebView for the main UI, idle CPU ≈ 0, < 150 MB RSS with 10
  threads.

---

## 9. Phases (single ordered table)

| Phase | Scope | Fixes | Acceptance check |
| --- | --- | --- | --- |
| **0. Decisions + hygiene** | Approve this doc; mark Docker/Apple VM executors deferred (code and tests kept, removed from default routing); remove Wasmtime (executor, CLI, tests, dependency, enum; Tier 1 re-targeted); untrack `graphify-out/`; `contracts/` skeleton; glossary in CONTEXT.md; mark `docs/AGENTS.md` as pending rewrite | H13, H15 | `uv run pytest` green; no `wasmtime` import; glossary merged |
| **1. Daemon + store + protocol** | `odessusd` under launchd; `control.sqlite` event log, receipts, outbox, recovery; JSON-RPC snapshot/subscribe; operator-capability split; Keychain secrets; env allowlist; incremental evidence; resource scheduler skeleton; current headless launch re-expressed as a Run | H5–H10, H12, H14, P1, P5, P17 | Client killed mid-run → run continues; reconnect has no gaps/dupes; `kill -9` daemon → every `running` row reconciled; a non-operator client can't approve; child env contains only allowlisted keys |
| **2. Plans, worktrees, checkpoints** | Plan/Step/Thread/Run model; local plan worktree outside the repo; checkpoint refs with hygiene; accept / revert-cascade; land prompt (Raise PR / Merge into local main / Keep / Discard); leases; `worktree.toml`; APFS clones; main-checkout guard | H1, H2, P4, P10, P13–P15 | Agent edit reviewable as a diff; revert of step 2 marks step 3 stale; nothing is pushed without the land prompt; Merge into local main refuses on a dirty main checkout; no `.env` in any checkpoint object |
| **3. Adapters + Seatbelt + approvals** | Capability-flagged adapters for your own signed-in CLIs: Claude stream-JSON, Codex app-server, then Antigravity (`agy`) and Cursor (`cursor-agent`); headless template as weak tier; `seatbelt` / `seatbelt_strict` profiles; prompt via protocol; approval bridging + permission modes; generated Seatbelt profile + proxy allowlist per provider; `odessus-mcp` stdio shim with limits | H3, H4, P3, P6 | Follow-up and interrupt work; a Supervised command waits for operator approval; under Seatbelt, writing outside the worktree, opening the daemon socket, and a direct network connect all fail while provider API calls succeed; delegation beyond depth 2 is refused |
| **4. SwiftUI MVP** | OdessusKit + app: sidebar, timeline, composer, approvals, diff, menu bar, notifications, SMAppService | — | Full loop from the app: plan → run → approve → diff → revert → land; idle CPU ≈ 0 |
| **5. Index** | `index.sqlite`; git-based Merkle views; tree-sitter chunks; FTS5 + ripgrep; embeddings in sqlite-vec; view-filtered hybrid query; FSEvents; exclusions; readiness | P9 | New worktree lexically searchable < 1 s on this repo; an edit re-embeds only that file; plan A never sees plan B's unlanded code; secrets never indexed |
| **6. Planner + router** | Generative planner with validation; Kev router via model host; sensitivity floor; deterministic-first step results; bake-off (after download approval); label capture | H11, P2, P8, P16, P18 | A goal yields an editable plan; routing evidence records probabilities; a model can't lower sensitivity; a failing test can't be passed by the model |
| **7. Parallel + best-of-N** | Sibling worktrees; file-set + hot-file gate; ordered 3-way replay; integrated re-check | P12 | Disjoint steps run concurrently; a conflicting replay returns to review; integrated check runs every time |
| **8. Deferred: isolated command targets** | Only if needed: Docker / Apple VM for one-off untrusted *commands* requested via `request_capability`; never for agents | P7 | A requested command runs in the container with allowlisted egress and no provider credentials; the agent itself stays on the host under Seatbelt |
| **9. Always-on remote clients** (post-MVP) | Daemon on an always-on Mac; authenticated remote transport; scheduled runs | — | A plan started from another device completes while the client is offline; reconnect replays from cursor |

Dependencies: 0 → 1 → 2 → 3 → 4. Phase 4 UI work can start on fixture event
streams once the Phase 1 contract is frozen. Phase 5 can start after Phase 2.
Phase 6 needs 3 and 5. Phase 7 needs 5 and 6. Phase 8 is deferred and
optional.

---

## 10. Decisions for you

| # | Decision | Recommendation |
| --- | --- | --- |
| D1 | Control plane language | Python daemon; Swift client only |
| D2 | Store | SQLite (two files); Postgres optional |
| D3 | Default target | **Decided:** `seatbelt` always on, `seatbelt_strict` for high sensitivity; `trusted_host` opt-in only; no VMs for agents |
| D4 | Planner default | Pluggable; a connected agent in plan mode until a local planner model is chosen |
| D5 | Router | **Decided:** Kev on MLX via mlx-lm (Kev's server in its own uv env); Kev-4B first, Kev-0.8B after fine-tuning; bake-off confirms |
| D6 | TUI | Freeze at Phase 4 (keeping it means also giving it an operator key) |
| D7 | Landing | **Decided:** local worktrees; at land time always ask Raise PR / Merge into local main / Keep / Discard; one commit per accepted step on the plan branch |
| D10 | Docker / Apple VM | **Decided:** retained but deferred; not used for agents (subscriptions only work on the host) |
| D8 | Parallel steps in v1 | Off; enable in Phase 7 |
| D9 | Embedding model | Pick in Phase 5 (≤ 1 GB resident) |

## 11. Must verify before the phase that depends on it

- **Phase 3:** each installed CLI's structured I/O, interrupt, and approval
  hooks (`claude 2.1.269`, `codex 0.147.0` app-server, `opencode 1.18.26`,
  `pi 0.85.1`, `gemini 0.46.0`, `agy 1.2.0`); whether its own sandbox nests
  inside ours or must be disabled; which Keychain/mach services and API hosts
  it needs.
- **Phase 3:** whether today's headless templates can write files at all in
  each CLI's default permission mode.
- **Phase 4:** Keychain access-group restriction works for an ad-hoc/dev-signed
  app, or a Developer ID signature is needed.
- **Phase 3:** `agy` and `cursor-agent` structured/headless protocols and the files, Keychain services, and hosts each needs under Seatbelt.
- **Phase 6:** Kev-4B real memory and latency on this M5 (mlx-lm backend) alongside 2 agents.

## Sources

- T3 Code: `docs/orchestration-v2/*`, `docs/internals/overview.md`, `docs/internals/providers.md`, `docs/user/permission-modes.md` — https://github.com/pingdotgg/t3code
- Cursor, "Securely indexing large codebases": https://cursor.com/blog/secure-codebase-indexing
- Cursor, "Improving agent with semantic search": https://cursor.com/blog/semsearch
- turbopuffer × Cursor: https://turbopuffer.com/customers/cursor
- Cursor forum, "Cursor 3: Worktrees & Best-of-N": https://forum.cursor.com/t/cursor-3-worktrees-best-of-n/156507
- Conductor, Git worktrees: https://www.conductor.build/docs/concepts/git-worktrees
- Claude Code worktree guide (secondary): https://www.verdent.ai/guides/claude-code-worktree-setup-guide
- Kev: https://github.com/jaredpalmer/kev
- Laya: https://huggingface.co/convaiinnovations/laya · laya-mlx: https://pyshine.com/Laya-Mlx-Apple-Silicon-Typed-Decisions/
- Clef / Jev / Strands Decider comparison: https://www.beri.net/article/cloudflare-clef-amazon-strands-decider-open-weight-decision-models-vs-jev-benchmarks-pricing
- Clef overview: https://www.eesel.ai/blog/cloudflare-clef · Jev launch: https://letsdatascience.com/news/typesafe-ai-launches-jev-decision-model-889a38c0
