# Odessus — Final Plan and Architecture

**Date:** 2026-10-19 (final revision)
**Status:** Final draft for operator sign-off — no product code yet
**Host:** Apple M5, 24 GB, macOS 27.0.1
**Inputs:** `master` @ `7a12ad0`; T3 Code (`pingdotgg/t3code`); Cursor indexing posts; decision-model benchmarks; local CLI and Seatbelt probes run on this Mac (§4.1, §5.6)
**Replaces:** the earlier 2026-10-19 drafts (in git history)
**Supersedes, when signed off:** the "Desktop application — Deferred" roadmap row; the "no SQLite control store" rule in `2026-08-27-trusted-host-control-plane-mvp.md`; the Wasmtime / Tier-2 wording in `docs/AGENTS.md`

---

## 0. The product in one paragraph

Odessus is a **native macOS app plus a local daemon** for supervising the
coding agents you already use: Claude Code, Codex, Antigravity (`agy`), Pi,
OpenCode, Gemini, and later Cursor's `cursor-agent`. They run **with your own
sign-ins**. Odessus doesn't host models for coding or run agents in VMs. It
**drives each agent's own structured protocol**, renders the conversation in a
T3-style UI, and keeps every agent **inside a Seatbelt sandbox, confined to a
local git worktree that only Odessus can commit in**. A **plan comes first**: a
generative model drafts the steps, **Kev (MLX via mlx-lm)** makes the typed
routing decisions, and deterministic policy and you make every decision that
matters. Before anything leaves the Mac, Odessus asks: **Raise PR** or **Merge
into local main**.

---

## 1. Architecture

```text
┌──────────────────────────── Odessus.app (SwiftUI, signed) ────────────────────────────┐
│ Sidebar Projects ▸ Plans ▸ Threads │ Timeline (chat, tools, approvals) │ Inspector     │
│ Menu-bar: runs, approvals, awake   │ Composer (agent, mode, Plan/Build) │ Plan·Diff·    │
│ ⌘K commands + code search          │                                    │ Term·Evidence │
│ OdessusKit: RPC client · generated contract types · in-order event reducer            │
│ Operator key (Keychain, ACL = Odessus.app only) signs operator commands               │
└───────────────▲───────────────────────────────────────────────────────────────────────┘
                │ JSON-RPC 2.0 · ~/.odessus/odessusd.sock (0600) · snapshot + subscribe(cursor)
┌───────────────┴──────────────────────── odessusd (Python, launchd user agent) ─────────┐
│ RPC ─► Command bus (serialized, idempotent receipts) ─► control.sqlite (events,       │
│        operator-command HMAC check                     projections, outbox)           │
│                                │                                                      │
│ Effect worker + Scheduler (runs, attempts, indexing, model loads, memory ceiling)     │
│   ├─ Agent adapters (capability flags) ── launch via Sandbox launcher ──┐             │
│   │    claude: stream-json + permission-prompt-tool + --mcp-config      │             │
│   │    codex:  app-server (stdio JSON-RPC), own sandbox OFF             │             │
│   │    agy:    --print stream-json in/out, --conversation resume        │             │
│   │    pi: RPC · opencode: server · gemini/others: headless (weak tier) │             │
│   ├─ Sandbox launcher: generated Seatbelt profile + per-session egress proxy          │
│   ├─ Workspace service: git worktrees, daemon-owned git, checkpoints, land            │
│   ├─ Index service ─► index.sqlite (Merkle views, chunks, FTS5, sqlite-vec)          │
│   ├─ Model host: Kev (kev.serve on mlx-lm, own uv env) · embedding model · LRU       │
│   ├─ Planner (pluggable: connected agent in plan mode │ LM Studio model)             │
│   └─ Per-session MCP socket ─► tools: search_code, find_symbol, ask_operator,         │
│                                request_capability, delegate (with limits)             │
│ Deterministic policy · Keychain secrets · incremental evidence · recovery on start   │
└──────────────────────────────────────────────────────────────────────────────────────┘
      │ spawns (Seatbelt-wrapped)                       │ only on "Raise PR"
      ▼                                                 ▼
  your agent CLIs ── HTTPS via proxy ──► their own provider APIs     git push / gh
```

### 1.1 Principles

1. **Your agents, your sign-ins.** Credentials stay where each CLI keeps them.
   Odessus never copies or proxies them.
2. **Models advise; code decides.** The planner and Kev suggest. Policy,
   sandbox, and the operator decide. Models can only make execution
   *stricter*.
3. **One lifecycle** (Plan → Step → Thread → Run → Checkpoint → Land). There
   are no special cases for ad-hoc chats.
4. **Agents write files; Odessus owns git.** Agents can't commit, rewrite
   refs, or plant hooks.
5. **Nothing leaves the Mac without asking.** The only outbound actions are
   the agents' own provider API calls (through the allowlist) and "Raise PR".
6. **Honest labels.** Every run records which sandbox actually enforced it.

---

## 2. Domain model

```text
Project            a repository on disk
└─ Plan            goal + steps; owns git worktree + branch odessus/<plan-slug>
   └─ Step         instructions, acceptance_check, depends_on, file set, sensitivity
      └─ Thread    the conversation executing the step (one provider thread at a time)
         └─ Run    one turn; ends with a Checkpoint
            └─ ExecutionNode tree   root turn · tools · approvals · sub-agents
```

- A plain chat is an **implicit one-step plan**.
- **App ids are primary; provider ids (session/conversation ids) are refs.**
  Switching provider mid-thread creates an explicit context-handoff artifact.
- Only the root node completes a run. Sub-agent completion never closes the
  parent.
- Event sourcing: commands are decided without I/O; events + projections +
  receipt commit in one transaction; side effects run from the outbox after
  commit; startup recovery retires effects tied to dead processes (T3 model).

---

## 3. Execution: agents on the host, always sandboxed

| Target | Enforcement | Used for |
| --- | --- | --- |
| `seatbelt` | generated Seatbelt profile (§5) + egress proxy | **every agent run (default)** |
| `seatbelt_strict` | `seatbelt` + egress limited to the provider's API hosts + Supervised permission mode forced + no `delegate` | high-sensitivity steps |
| `trusted_host` | none | explicit per-launch opt-in, always shown as a warning; main-checkout guard on |
| `docker`, `apple_virtualization` | container / VM | **retained, deferred**: later, only for one-off untrusted *commands* via `request_capability`, never agents |
| `firecracker` | — | retained, deferred |
| ~~`wasmtime`~~ | — | **removed** (local, in-process, but only a 1 MB byte-sum operation) |

**Why no VMs for agents:** subscription logins live in the macOS Keychain and
each CLI's state directory. They don't exist inside a Linux VM, so a VM would
force API keys and drop your subscriptions. **Why still sandboxed:** the agent
runs shell commands on your Mac. Seatbelt is the boundary.

**Sensitivity floor:** `floor = max(operator setting, repo signals, step
declaration)`. The planner and Kev may raise it, never lower it, because they
read repo text that could be hostile.

---

## 4. Agent adapters

### 4.1 What's installed and what each one offers (checked on this Mac)

| Agent | Version | Structured protocol | Multi-turn / resume | Approvals into Odessus | MCP injection | Own sandbox |
| --- | --- | --- | --- | --- | --- | --- |
| **Claude Code** | 2.1.302 (Homebrew cask) | `--print --input-format stream-json --output-format stream-json` | stdin NDJSON turns; `--session-id`, `--resume` | `--permission-mode` + **`--permission-prompt-tool`** routed to our MCP tool | **per session**: `--mcp-config <file> --strict-mcp-config` | opt-in; leave off inside ours |
| **Codex** | 0.147.0 | **`codex app-server`** (JSON-RPC over stdio; `generate-json-schema` available) | native threads/turns, interrupt, rollback | **native approval requests** (`-a` policy) | **per session**: `-c mcp_servers.odessus...` | **must be OFF** (`-s danger-full-access` inside ours): Codex's Seatbelt fails when nested (probe: `sandbox_apply: Operation not permitted`) |
| **Antigravity `agy`** | **1.4.0** | **Verified:** `--input-format stream-json --output-format stream-json --print=` (empty `--print=` value required); stdin line `{"event":"user","message":{"role":"user","content":"…"}}` | `--conversation <id>` (id from the `init` event), `--continue` | **Verified: no approval round-trip in headless mode.** A tool that needs permission is **auto-denied**: its `step_update` goes to `state: ERROR`, and `result.denied_actions` lists it, while the run still ends `status: SUCCESS`, exit 0. Allow rules live in `settings.json` `permissions.allow` (e.g. `write_file(<target>)`). `--dangerously-skip-permissions` is never used. See §4.4 | **global only** (`agy mcp add`) → one-time, consented static `odessus` entry (§4.3) | `--sandbox` exists; leave off inside ours |
| **Pi** | 0.85.1 | RPC mode | native session files | via its own extension model | T3 uses a namespaced bridge | — |
| **OpenCode** | 1.18.26 | server API | native | native | per-thread entry (T3 pattern) | — |
| **Gemini CLI** | 0.46.0 | headless (weak tier until checked) | — | — | — | — |
| **Cursor `cursor-agent`** | **not installed** | to check once installed (T3 uses the Cursor Agent SDK) | — | — | — | — |

State each CLI needs under Seatbelt, observed on this Mac:

- **Claude:** Keychain item `Claude Code-credentials`, plus `~/.claude/` and
  `~/.claude.json`.
- **Codex:** `~/.codex/` (including `auth.json`).
- **agy:** `~/.gemini/antigravity-cli/`, `~/.gemini/antigravity/` (the
  `~/.gemini` tree is shared with the IDE and Gemini).

### 4.2 Adapter contract

Each adapter declares a **capability record**: threads, turns, interrupt,
steering, approvals, plan events, sub-agents, rollback, streaming, and
terminal-status quality. It also declares a **sandbox manifest**: state paths
(read/write), Keychain services, provider API hosts, required environment
keys, and whether its own sandbox must be disabled. Orchestration branches on
capabilities, never on agent names.

- Prompts always go over stdin or the protocol, never argv.
- Environment = per-adapter allowlist + proxy variables + `ODESSUS_SESSION_SOCKET`.
  No `os.environ.copy()`.
- An unknown protocol (e.g. Gemini until verified) runs on the **weak tier**:
  one prompt per run, no approvals, `seatbelt_strict` only.

### 4.3 How Odessus tools reach each agent (MCP)

- **Per-session socket:** `~/.odessus/run/<session>/mcp.sock`, the only daemon
  endpoint the sandbox can reach. It exposes **agent tools only**:
  `search_code`, `find_symbol`, `ask_operator`, `request_capability`, and
  `delegate`/`wait` (depth ≤ 2, bounded child runs, bounded pending approvals,
  token/time budget). No operator methods exist on it.
- **`odessus-mcp`:** a tiny stdio MCP shim. It reads `ODESSUS_SESSION_SOCKET`
  and bridges to that socket. Outside an Odessus session it exposes nothing.
- **Wiring:** Claude and Codex get the shim per session. **For agy, Odessus
  asks once** to add a single static entry (`agy mcp add odessus odessus-mcp`),
  shows exactly what it writes, and offers removal. agy sessions outside
  Odessus see an empty tool list.

### 4.4 agy adapter: what the live probe showed

**Probes:** two signed-in turns in a scratch git repo on 2026-10-19
(≈21k tokens each), with the same prompt both times: write `probe.txt`
containing `ok`, then run `ls`. Probe 1 used the default mode; probe 2 used
`--mode accept-edits`.

**Wire format**

| Direction | Shape |
| --- | --- |
| stdin, one line per turn | `{"event":"user","message":{"role":"user","content":"<prompt>"}}` |
| `init` | `conversation_id`, `cwd`, the full tool list (incl. `run_command`, `write_to_file`, `ask_permission`, `browser_*`, `invoke_subagent`, `schedule`, `call_mcp_tool`), `permission_mode: "request-review"` |
| `step_update` | `step_index`, `state` (`ACTIVE` / `DONE` / `ERROR`), `step_type` (`user_input` / `agent_response` / `tool`), `tool_name`, `tool_info.parameters` / `output` / `error`, per-step `usage` |
| `result` | `status`, `response`, `num_turns`, `usage`, **`denied_actions[]`** |

Two input mistakes are rejected with clear errors: a missing `event` field, and
`message` sent as a string.

**What happened (probe 1, default mode)**

1. agy read one of your own plugin skills
   (`~/.gemini/config/plugins/superpowers/.../SKILL.md`) before acting. Agents
   load user-global plugins and skills, so the Seatbelt read rules must allow
   `~/.gemini/config` for agy.
2. It tried `write_to_file` → **denied immediately**:
   `permission check failed for write_file …`. stderr says headless mode
   "cannot prompt", and suggests a `permissions.allow` rule or
   `--dangerously-skip-permissions`.
3. The run still finished `status: SUCCESS`, exit 0, with
   `denied_actions: [{"action":"write_file"}]`. Nothing was written. The `ls`
   step never ran.

**What happened (probe 2, `--mode accept-edits`)**

1. `write_to_file` **succeeded**: `probe.txt` was created containing `ok`.
2. `run_command ls` was **still auto-denied**:
   `permission check failed for unsandboxed "ls": user denied permission…`.
   The denial text also tells the model not to work around it with other
   tools.
3. The run again ended `status: SUCCESS`, exit 0, with
   `denied_actions: [{"action":"command"}]`.
4. `init.permission_mode` stayed `"request-review"` even with
   `--mode accept-edits`, so that field doesn't reflect `--mode`. The adapter
   records the mode it passed, not the one reported.
5. `denied_actions` gives only the action type. **The exact target (e.g.
   `CommandLine: "ls"`) is only in the failing `step_update`**, so the adapter
   builds approval cards from step updates.
6. The word **"unsandboxed"** suggests agy treats commands differently under
   its own `--sandbox`. That flag likely conflicts with ours (as Codex's did)
   and hasn't been tested.

**Consequences for Odessus**

- **agy can't be supervised live.** Unlike Claude (`--permission-prompt-tool`)
  and Codex (app-server approval requests), agy can't pause a turn and ask us.
  Its capability record is `approvals: deny_and_report`.
- **Exit code and `status` are not success signals for agy.** The adapter
  marks a run `needs_approval` whenever `denied_actions` is non-empty or any
  tool step ends in `ERROR` with a permission error.
- **Approval flow for agy = deny → ask → retry:**
  1. a denied action becomes an Odessus approval card showing the tool and
     its exact parameters;
  2. on approval, Odessus adds a **narrow allow rule** (exact tool + target
     inside the worktree) and re-sends the request on the same
     `--conversation`;
  3. denying ends the step `needs_review`.
  Where that rule can live without editing your global agy settings
  (a per-project or per-worktree settings file) is **not yet verified**. Until
  it is, Odessus never edits global agy settings silently.
- **Default agy mode for Odessus: `--mode accept-edits` (verified).** File edits
  go through without a deny-retry loop. That's safe because Seatbelt already
  confines every write to the worktree, so agy's edit prompt adds nothing.
- **Commands are where approvals matter.** In accept-edits mode every
  `run_command` is denied unless an allow rule matches. So, by Odessus
  permission mode:
  - **Supervised:** deny → approval card (exact `CommandLine`) → narrow
    `command(<exact command>)` allow rule → retry on the same
    `--conversation`;
  - **Auto:** `--mode auto` (agy's own review); anything it still denies falls
    back to the Supervised flow;
  - **Full access:** never `--dangerously-skip-permissions`. Instead, a broad
    allow rule for commands is used *only while* Seatbelt is active, so the OS
    sandbox stays the boundary.
- **Cost of deny → retry:** every denied command costs one extra turn
  (≈3k tokens of context reuse in probe 2, since the cache was hit). For
  command-heavy steps, pre-approving the step's expected commands (e.g. the
  test command from its acceptance check) at step start avoids most retries.
- **Map `step_update` to execution nodes:** `tool` steps become tool nodes,
  `agent_response` steps become assistant messages, and usage is summed per
  run. The run ends when `result` arrives.

---

## 5. The Seatbelt idea, in detail

### 5.1 Goal

Run an unmodified agent CLI, on your login, so that it **can**:

- read your toolchains and the repo;
- write the plan worktree, its own state, and temp files;
- reach its own provider API (and approved hosts) through our proxy;
- call Odessus tools.

And **cannot**:

- write anywhere else, or touch git metadata;
- read secrets outside its own;
- open sockets to the internet directly;
- reach the daemon's operator socket;
- escape the sandbox through other macOS services.

### 5.2 Profile shape (generated per run, stored as evidence)

```scheme
(version 1)
(deny default)
(import "system.sb")                         ; base system services (verify name on macOS 27)

;; processes: the agent and its tools may run, but not the known escape hatches
(allow process-fork)
(allow process-exec)
(deny  process-exec (literal "/usr/bin/open") (literal "/usr/bin/osascript")
                    (literal "/bin/launchctl") (literal "/usr/bin/crontab")
                    (literal "/usr/bin/at") (literal "/usr/bin/sandbox-exec"))
(allow signal (target same-sandbox))
(allow sysctl-read)

;; reads: broad, with a deny-list of secrets and other apps' data
(allow file-read*)
(deny  file-read* (subpath "~/.ssh") (subpath "~/.gnupg") (subpath "~/.aws")
                  (subpath "~/.odessus") (subpath "~/Library/Keychains")
                  (subpath "~/Library/Application Support/Google/Chrome")
                  (subpath "~/Library/Cookies") (subpath "~/Library/Messages")
                  (subpath "~/Library/Mail") <other agents' state dirs>)

;; writes: worktree (except its .git pointer), own state, per-run temp
(allow file-write* (subpath "<worktree>") (subpath "<run tmp>")
                   <adapter state paths> (literal "/dev/null") (regex #"^/dev/tty") (regex #"^/dev/fd/"))
(deny  file-write* (literal "<worktree>/.git") (subpath "<repo>/.git"))

;; network: only the per-session proxy and the per-session MCP socket
(deny  network*)
(allow network-outbound (remote ip "localhost:<proxy-port>"))
(allow network-outbound (remote unix-socket (path-literal "~/.odessus/run/<session>/mcp.sock")))

;; mach services: only what the adapter declares (Keychain for Claude, etc.)
(allow mach-lookup (global-name <adapter-declared services>))
(deny  mach-lookup (global-name "com.apple.coreservices.launchservicesd"))
(deny  appleevent-send)
```

`~` and `<…>` are expanded by the generator to absolute paths. The exact
operation names, rule-precedence behavior, and the system base import are
**verified by the Phase 3 probe suite** (§5.6) before any of this ships.

### 5.3 Git: agents write files, Odessus owns git (closes S1)

A real `git worktree` keeps its metadata in the **main repo's `.git`**, and
the worktree's `.git` file points there. If agents could write to it, they
could plant **hooks** (code that later runs *outside* the sandbox when you use
git), change `config`, move `main`, or repoint the worktree. So:

- the main `.git` and the worktree's `.git` pointer file are **read-only to
  agents**: `git status`, `diff`, and `log` work, while `commit` and `stash`
  fail;
- the agent's instructions say "Odessus checkpoints your work after every
  turn; do not commit";
- the daemon (outside the sandbox) creates checkpoints, accepts steps, and
  lands. It runs git with `-c core.hooksPath=/dev/null -c core.fsmonitor=false`
  so no repo-supplied code ever executes.

### 5.4 Network

- Seatbelt can't filter by hostname, so **all** outbound traffic except
  localhost is denied, and every agent gets `HTTPS_PROXY`/`HTTP_PROXY`
  pointing at a **per-session instance of the existing Go egress proxy**. The
  proxy allows `CONNECT` only to the adapter's declared provider hosts plus
  hosts you approved for the step.
- Node-based CLIs need `NODE_USE_ENV_PROXY=1` to honor proxy variables (to
  verify per CLI). A tool that ignores the proxy just fails to connect; it
  can't bypass it.
- DNS isn't needed by clients that use the proxy. DNS lookup services are
  denied in `seatbelt_strict` to close DNS exfiltration (verify impact in
  `seatbelt`).

### 5.5 Escape hatches and how they're closed

| # | Vector | Control |
| --- | --- | --- |
| S1 | git hooks/config/refs in the main `.git`; repointing the worktree `.git` file | §5.3 read-only git + daemon git with hooks disabled |
| S2 | `open -a Terminal …`, AppleScript, LaunchServices → a process *outside* the sandbox | deny exec of `open`/`osascript`, `appleevent-send`, LaunchServices lookup |
| S3 | launchd jobs, cron, `at`, shell rc files, `~/Library/LaunchAgents` | deny those execs; writes outside the worktree are already denied |
| S4 | the daemon operator socket | not readable or connectable from the sandbox; operator commands also need the app's Keychain-held key |
| S5 | direct network / DNS exfiltration | deny-all network except proxy + MCP socket; DNS denied in strict |
| S6 | Keychain: agent tries to read other items | macOS per-item ACLs prompt for any other binary; the app warns "never allow Keychain prompts during agent runs"; strict mode allows only the adapter's own service |
| S7 | files that run code later, outside the sandbox (`.vscode/tasks.json` autorun, `.envrc`, `.github/workflows`, package scripts, `.gitattributes`) | can't be blocked (they're the agent's legitimate output); the Diff view **flags execution-relevant files** and Land requires you to acknowledge them |
| S8 | `sandbox-exec` deprecation | if Seatbelt fails at launch, runs are **blocked** with a reason, never silently moved to `trusted_host` |
| S9 | agent's own sandbox nesting (Codex) | adapter disables it; ours is the single, recorded boundary |

### 5.6 Probe results so far, and the probe suite

Run on this Mac on 2026-10-19:

- writes inside an allowed subpath succeed and writes outside are denied
  (`Operation not permitted`);
- outbound HTTPS with network denied fails (curl exit 7);
- plain `sandbox-exec` nested in `sandbox-exec` works, but **`codex sandbox`
  inside our sandbox fails with `sandbox_apply: Operation not permitted`**.

These probes ran inside this development harness, so they're repeated under
plain launchd in Phase 3.

**Phase 3 probe suite** (automated, run on every macOS update): write
outside the worktree, write `.git/hooks`, rewrite the worktree `.git` file,
`open -a Terminal`, `osascript`, `launchctl submit`, `curl` direct,
`curl` via proxy to an allowed and a disallowed host, connect to the operator
socket, read `~/.ssh`, Keychain read of a foreign item, and each adapter's
real sign-in/API call. Every item must give the expected allow/deny result.

---

## 6. Workflow: local worktrees and the land prompt

### 6.1 Compared with other tools

| Model | Used by | Where it breaks |
| --- | --- | --- |
| In place on your branch | Claude Code / Codex CLI default, Aider | one agent at a time; edits mix with yours |
| Worktree + branch per agent/task | Claude Code `--worktree`, Cursor `/worktree` `/best-of-n` `/apply-worktree`, Conductor, T3 | branch sprawl, per-worktree setup, conflicts found at merge, agents can commit/push themselves |
| Cloud sandbox + PR | Codex cloud, Cursor background agents, Devin | remote, credentials, cost; not local-first |
| **Odessus** | — | one worktree per plan, checkpoints instead of commits, agents can't touch git, merging always asks first |

### 6.2 Rules

1. **One local git worktree + one branch per plan**: `odessus/<plan-slug>` from
   a recorded base, at `~/.odessus/worktrees/<repo-id>/<plan-slug>` (outside
   the repo).
2. **Every run ends in a checkpoint**: a daemon-made snapshot commit at
   `refs/odessus/cp/<plan>/<step>/<run>`, not on any branch. It excludes
   ignored files and secret patterns (`.env*`, `*.pem`, `id_*`, key-like
   content).
3. **Accepting a step** advances the plan branch by one commit.
4. **Sequential by default**; parallel steps and best-of-N use sibling
   worktrees and are **off in v1**. They're enabled in Phase 7 with a gate:
   disjoint file sets, no hot files, and the acceptance check re-run on the
   integrated tree.
5. **Revert cascades**: reverting step *k* resets to *k−1* and marks later
   steps `stale` (re-run or discard).
6. **Land, always with a prompt:**
   1. Odessus merges your current local `main` into the plan branch **inside
      the plan worktree**, has an agent resolve conflicts, and re-runs the
      checks. Your checkout is untouched.
   2. The Diff view lists execution-relevant files (S7) for acknowledgement.
   3. **You choose:**
      - **Raise PR**: push `odessus/<plan>`, open the PR. The only outbound git
        action.
      - **Merge into local main**: fast-forward `main`; only if your main
        checkout is clean and on `main`, otherwise it refuses and explains.
        Odessus never stashes or resets.
      - **Keep branch** (decide later) or **Discard**.
7. **Cleanup by leases**: a worktree is kept while a run, an unlanded step, or
   an open PR needs it.
8. **Cheap worktrees**: `.odessus/worktree.toml` setup hooks (run as recorded
   effects), APFS `clonefile` for `node_modules`/`.venv`/caches, ports derived
   from the worktree path.

---

## 7. Codebase index (Cursor-style, local)

> **Update (2026-10-19, research note `docs/research/2026-10-19-cursor-indexing-and-regex-search.md`):**
> Cursor retired server-side embedding search in July 2026. Its Search docs
> say Instant Grep "builds and queries its index on your machine" and Cursor
> "does not store embeddings of your codebase for search". Odessus therefore
> makes the **sparse n-gram regex index the primary search** (implemented in
> `server/odessus/index/regex_index.py`), and keeps EmbeddingGemma 2 semantic
> search as an optional layer for conceptual queries.

- **Merkle views from git:** leaf = (path, git blob id). Clean files are free
  (`git ls-tree`); only dirty or untracked files are hashed. There's one root
  per worktree state and per checkpoint.
- **Content-addressed chunks:** tree-sitter AST chunks keyed by
  H(text, language, chunker version). Embeddings are keyed by
  (chunk, model). Worktrees share about 100% of their base's blobs, so a new
  worktree is searchable immediately (this replaces Cursor's simhash reuse).
- **Hybrid query:** embeddings (sqlite-vec) + FTS5 trigram + ripgrep + exact
  symbols → rerank → **keep only hits whose blob is in the caller's view**
  (local equivalent of Cursor's content proofs) → read lines from disk.
- **Sync:** FSEvents per active worktree; low-priority scheduler jobs;
  honest readiness labels (lexical-only until semantic coverage is ready).
- **Exclusions:** the same secret patterns as checkpoints, plus binaries,
  generated/vendored files, and `.odessusignore`. The index never informs
  policy.
- Lives in a separate `index.sqlite`. graphify stays a developer tool, and
  `graphify-out/` is untracked.

---

## 8. Planner and router

| Job | Who |
| --- | --- |
| Draft the plan text | Pluggable: a **connected agent in plan mode** (default until a local planner model is chosen) or an LM Studio model; strict JSON Schema, bounded steps, validated, operator-approved |
| Typed decisions: agent, sensitivity *raise*, needs network, writes code, difficulty, parallel-safe, triage of non-executable results | **Kev on MLX via mlx-lm** |
| Pass/fail of a step | **Deterministic acceptance check first** (exit code); Kev only for non-executable or ambiguous checks |
| Target, blocks, approvals, land | Policy + operator |

**Kev runtime:** `kev.serve` (extras `serve`/`mlx`) uses **mlx-lm
`>=0.31.3,<0.32`** on Apple Silicon and serves `POST /v1/systemone` on
127.0.0.1. It runs in its **own uv environment** (Kev needs Python 3.12–3.13
and still installs torch/transformers/peft) as a supervised child. Plain
`mlx_lm.server` can't serve it, because Kev answers through its own pointer
head on base + LoRA. A slim mlx-lm-only loader is an optional later
optimization.

**Model choice:** Kev-4B first (M5: 721 ms for 5 questions, 136 ms cached),
moving to Kev-0.8B once it's fine-tuned on Odessus labels. Clef/Clef-flash
don't fit or have no MLX path; Jev is hosted and closed. laya-mlx is only an
optional yes/no pre-gate.

**Bake-off before locking in:** about 150 labeled steps from this repo. Pass
bars: agent accuracy ≥ 0.80 and ≥ the current LM Studio router; better
calibration; p50 ≤ 300 ms warm; ≤ 6 GB resident with 2 agents running; low
confidence when no agent fits. This needs your go-ahead for model downloads.

**Training flywheel:** labels only from explicit operator choices,
deterministic outcomes, and blind review samples (silently accepting a default
is not a label). Training is local by default; off-box training is opt-in with
scrubbed states. A new checkpoint is promoted only if it wins on held-out data,
and promotion is reversible.

**Memory budget (24 GB):** the scheduler keeps at most one resident model per
role (Kev ≈ 8 GB → ≈ 2 GB after the switch to 0.8B; embeddings ≤ 1 GB; planner
0 GB when an agent plans) and never loads past the ceiling. Health checks
never download or load models.

---

## 9. Security model summary

| Threat | Control |
| --- | --- |
| Agent writes outside its work | Seatbelt write allow-list (§5.2) |
| Agent tampers with git or plants hooks | read-only `.git`, daemon-owned git with hooks off (§5.3) |
| Agent exfiltrates over the network | deny-all + per-session hostname-allowlisting proxy (§5.4) |
| Agent escapes via macOS services | exec/AppleEvent/LaunchServices denies + probe suite (§5.5) |
| Agent approves its own requests | operator commands need the Keychain-held app key; operator socket unreachable from the sandbox |
| Prompt-injected repo steers routing | sensitivity floor: models can only raise it |
| Secrets leak into checkpoints, index, evidence | shared secret-pattern exclusions; Keychain secrets; evidence redaction |
| Runaway delegation or approval spam | per-session MCP limits and budgets |
| Agent output runs code later (IDE tasks, CI, scripts) | flagged in Diff; acknowledged at Land |
| Silent weakening | blocks are explicit; nothing ever falls back to `trusted_host` silently |

---

## 10. SwiftUI app

T3 layout, native: `NavigationSplitView` with **Projects ▸ Plans ▸ Threads**
(idle / running / waiting / stale / failed), a timeline with inline approval
and plan cards, a composer with agent / model / permission mode / Plan ↔ Build
/ target badge, and an inspector with Plan · Diff (with an execution-relevant
files banner) · Terminal (SwiftTerm) · Evidence. Also a menu-bar extra (runs,
approvals, awake assertion), notifications, and ⌘K. State is an `@Observable`
store with snapshot + in-order events and per-thread subscriptions. Budget:
no WebView main UI, idle CPU ≈ 0, < 150 MB RSS with 10 threads.

---

## 11. Phases (final)

| Phase | Scope | Acceptance check |
| --- | --- | --- |
| **0. Hygiene + sign-off** | Sign off this doc; remove Wasmtime; mark Docker/Apple VM deferred (code kept, out of routing); untrack `graphify-out/`; `contracts/` skeleton; CONTEXT.md glossary; flag `docs/AGENTS.md` for rewrite | tests green; no `wasmtime` import; routing never selects Docker/VM |
| **1. Daemon + store + protocol** | `odessusd` (launchd); `control.sqlite` events/receipts/outbox; recovery; JSON-RPC snapshot/subscribe; operator-key split; Keychain secrets; env allowlist; incremental evidence; scheduler skeleton | client killed mid-run → run continues; reconnect without gaps/dupes; `kill -9` daemon → all runs reconciled; non-operator client can't approve |
| **2. Plans + worktrees + checkpoints + land** | Domain model; plan worktree outside repo; daemon-owned git; checkpoint refs with secret exclusions; accept, revert cascade; **land prompt** (PR / local main / keep / discard) with up-to-date merge in the plan worktree; leases; `worktree.toml`; APFS clones | edit reviewable as diff; revert marks later steps stale; nothing pushed without the prompt; merge into local main refuses on a dirty checkout; no `.env` in any checkpoint |
| **3. Seatbelt + adapters + approvals** | Profile generator + per-session proxy + probe suite (§5.6); adapters: **Claude** (stream-json, permission-prompt-tool, per-session MCP), **Codex** (app-server, own sandbox off), **agy** (stream-json, conversation resume, consented MCP entry); weak tier for the rest; `odessus-mcp` + per-session socket with limits | probe suite fully green; each adapter does a real signed-in turn through the proxy; a Supervised command waits for approval; `git commit` from the agent fails while the daemon checkpoint succeeds |
| **4. SwiftUI MVP** | OdessusKit + app + menu bar + notifications + SMAppService + operator key | plan → run → approve → diff → revert → land entirely from the app; idle CPU ≈ 0 |
| **5. Index** | `index.sqlite`; Merkle views; tree-sitter; FTS5 + ripgrep; embeddings; view-filtered hybrid search; FSEvents; exclusions | new worktree searchable < 1 s; edit re-embeds only that file; no cross-plan leakage; secrets never indexed |
| **6. Planner + Kev router** | Pluggable planner; Kev via model host on mlx-lm; sensitivity floor; deterministic-first results; bake-off (after download approval); label capture | editable plan from a goal; routing evidence has probabilities; models can't lower sensitivity; failing tests can't pass |
| **7. Parallel + best-of-N** | Sibling worktrees; file-set + hot-file gate; ordered replay; integrated re-check | concurrent disjoint steps; conflicting replay returns to review |
| **8. More agents** | `cursor-agent` adapter once installed; Pi/OpenCode rich adapters; optional import of existing provider sessions | each passes the probe suite and a real turn |
| **Deferred** | Docker/Apple VM for one-off untrusted commands; always-on remote clients; Firecracker | — |

Order: 0 → 1 → 2 → 3 → 4. UI work can start on fixture streams once the
Phase 1 contract is frozen. Phase 5 can start after Phase 2. Phase 6 needs 3
and 5. Phase 7 needs 5 and 6.

---

## 12. Decisions

| # | Decision | Status |
| --- | --- | --- |
| D1 | Python daemon, Swift client | Decided |
| D2 | SQLite (`control.sqlite` + `index.sqlite`); Postgres optional | Decided |
| D3 | Agents on host, always Seatbelt-sandboxed; `seatbelt_strict` for high sensitivity; `trusted_host` opt-in only | Decided |
| D4 | No VMs for agents; Docker/Apple VM retained, deferred | Decided |
| D5 | Kev on MLX via mlx-lm, own uv env; Kev-4B → Kev-0.8B; bake-off confirms | Decided |
| D6 | Local worktrees; agents can't touch git; land prompt: Raise PR / Merge into local main / Keep / Discard | Decided |
| D7 | Planner default: connected agent in plan mode until a local planner model is chosen | Proposed |
| D8 | Parallel steps off in v1 | Proposed |
| D9 | TUI frozen at Phase 4 | Proposed |
| D10 | Embedding model: **EmbeddingGemma 2** (Apache-2.0; 768-dim, Matryoshka 512/256/128; 8k context; MTEB code 78.68 at 768d). Served locally via LM Studio `/v1/embeddings` (GGUF); documents embedded as `title: none` so vectors cache by chunk id; queries as `task: code retrieval`. The MLX build needs a pinned mlx-vlm branch, so it's a later option | Decided |

## 13. Still to verify (each blocks only its own phase)

- **Phase 3:** the exact Seatbelt operation names/precedence and the base
  import on macOS 27; that the probe suite passes outside this dev harness;
  each CLI's proxy behavior (including `NODE_USE_ENV_PROXY`); Claude's
  Keychain mach services; agy's credential storage; a per-project
  (non-global) location for agy `permissions.allow` rules, and whether the
  denial→retry on `--conversation` picks up a newly added rule without a
  restart; how agy `--sandbox` interacts with ours (§4.4);
  Codex app-server approval flow with `-s danger-full-access` inside ours.
- **Phase 4:** Keychain access-group restriction for the app's signing
  identity (ad-hoc vs Developer ID).
- **Phase 6:** Kev-4B memory/latency on this M5 alongside 2 agents.
- **Phase 8:** `cursor-agent` protocol once installed.

## Sources

- T3 Code: `docs/orchestration-v2/*`, `docs/internals/{overview,providers}.md`, `docs/user/{permission-modes,providers-antigravity}.md` — https://github.com/pingdotgg/t3code
- Cursor indexing: https://cursor.com/blog/secure-codebase-indexing · https://cursor.com/blog/semsearch · https://turbopuffer.com/customers/cursor
- Worktree tools: https://forum.cursor.com/t/cursor-3-worktrees-best-of-n/156507 · https://www.conductor.build/docs/concepts/git-worktrees · https://www.verdent.ai/guides/claude-code-worktree-setup-guide
- Kev: https://github.com/jaredpalmer/kev (pyproject: `mlx-lm>=0.31.3,<0.32` on darwin/arm64)
- Laya: https://huggingface.co/convaiinnovations/laya · https://pyshine.com/Laya-Mlx-Apple-Silicon-Typed-Decisions/
- Decision-model comparison: https://www.beri.net/article/cloudflare-clef-amazon-strands-decider-open-weight-decision-models-vs-jev-benchmarks-pricing
- Local checks on this Mac: live agy 1.4.0 stream-json turn (§4.4), `agy --help`, `claude --help` (2.1.302), `codex app-server --help` / `codex sandbox --help` (0.147.0), Seatbelt probes (§5.6)
