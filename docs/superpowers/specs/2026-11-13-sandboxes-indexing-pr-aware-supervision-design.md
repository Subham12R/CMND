# Docker Sandboxes, Merkle Indexing, PR-Aware Sessions, and herdr Interop

**Date:** 2026-11-13
**Status:** Approved direction; first slice implemented, rest planned
**Parents:** `2026-08-24-container-tier-and-remote-firecracker-addendum.md`,
`2026-09-16-local-docker-allowlisted-egress-design.md`
**Plan:** `../plans/2026-11-13-sandboxes-indexing-pr-aware-supervision-plan.md`

## Goal

Replace the planned Firecracker path with Docker Sandboxes (`sbx`) for
per-session microVM isolation, make sessions understand the git base and
pull-request stack they belong to, add an incremental Merkle-tree index in the
style Cursor published, and interoperate with herdr and T3 Code without
depending on either.

## Sources and what was actually verified

| Source | How it was read | Used for |
| --- | --- | --- |
| T3 Code (`pingdotgg/t3code`, MIT) | `docs/internals/overview.md` read in full; repo cloned and inspected; per-file base-branch code **not** read | Server-owns-everything model, event-sourced orchestrator, hidden-ref checkpoints, PR sync after runs, multi-PR stack links |
| Cursor "Securely indexing large codebases" | Blog post read | Merkle tree, subtree-descending sync, embedding cache by chunk hash, simhash seeding, proof-of-possession filtering |
| Docker Sandboxes | Narrative docs (`/ai/sandboxes/*`) read as markdown; CLI reference pages are empty stubs | microVM isolation model, host-side credential-injecting proxy, global deny-by-default network policy, direct-mount vs `--clone` |
| herdr 0.9.3 | Installed binary: `--help`, `herdr api schema --json` (protocol 22) | Status vocabulary, worktree and workspace-metadata API |

Not done, deliberately: no vendor binary was decompiled. Cursor's design is
implemented from its published description only; REA is not used on Cursor.

## Decisions

1. **`docker_sandbox` is its own isolation label.** It is a microVM with a
   separate kernel and its own Docker engine, so it is never reported as
   `docker` (container) and never as `apple_virtualization`.
2. **Treat `sbx` network policy as host-global until proven otherwise.** The
   narrative docs describe a global policy whose defaults include broad
   wildcards (`*.googleapis.com`); `sbx policy --help` (v0.53.0) says rules
   "can apply globally across all sandboxes or be scoped to one sandbox", and
   there is a `policy check` subcommand. Per-sandbox scoping and `policy check`
   could replace the verify-global approach, but their help is gated behind
   sign-in and is unread. Until then Odessus:
   - never edits the operator's global policy;
   - runs a sandbox only when every host in `sbx policy ls` is inside the
     operator's explicit allowlist (wildcards and unparseable output fail);
   - refuses `network: none`, which `sbx` cannot guarantee per sandbox; offline
     work stays on `docker` or `apple_virtualization`.
3. **Routing.** Allowlisted-network Tier-2 tasks prefer `docker_sandbox` over
   `docker`. High-sensitivity tasks never route to it until Phase 0/5 prove it
   (they keep the Apple VM). Registration in `odessus run` is opt-in via
   `ODESSUS_DOCKER_SANDBOX=1`, because installing a CLI must not silently change
   routing.
4. **Secrets never enter the sandbox environment.** `sbx` injects credentials
   at its host proxy (`sbx secret set`); the executor blocks any `env`.
5. **Only the disposable per-session workspace copy is mounted.** `sbx` direct
   mounts are read-write on the host, and files that run implicitly (git hooks,
   Makefiles, `package.json` scripts) would otherwise affect the real checkout.
6. **Firecracker is retained but unscheduled.** It leaves the roadmap's active
   path; deletion waits for the `docker_sandbox` proof (Phase 6).
7. **Git and the repository are untrusted input.** Every git call disables
   `core.fsmonitor` and hooks (verified: an unprotected `git status` executes a
   repo-chosen command), never prompts, never contacts a remote, and never
   records remote URLs.

## Architecture

```text
SessionRunner
  ├─ inspect_git()           git_context.json  (head, base_ref, base_commit, merge_base, dirty)
  ├─ MerkleTree(before)      ──┐
  ├─ backend.execute()         ├─ changes.json (added / removed / modified paths + root hashes)
  └─ MerkleTree(after)       ──┘
backends: wasmtime | docker (container) | docker_sandbox (microVM) | apple_virtualization | trusted_host
```

Evidence records paths and hashes only, never file contents.

## Merkle index

* File leaf = SHA-256 of content; directory = hash over `(kind, name, child)`;
  `F`/`D`/`L` domain tags prevent file/directory collisions.
* Symlinks hashed by target text, never followed.
* Default excludes: VCS metadata, dependency trees, caches, and secret-looking
  files (`.env*`, `*.pem`, `*.key`, `id_rsa*`, ...). Change evidence opts
  secrets back in (hash only) so a modified `.env` is still visible.
* `diff()` descends only into directories whose hash differs.
* `simhash()` (64-bit, over content hashes, rename-insensitive) seeds a new
  worktree's index from a similar existing one.
* `chunk_text()` gives content-addressed chunks so unchanged chunks hit an
  embedding cache. Boundaries are line-count based: an in-place edit leaves
  other chunks stable; inserting lines shifts later ones.
* `possession_filter()` keeps only results whose path **and** hash match the
  local tree. Locally this needs no server-side proof store.
* Retrieval never authorizes anything (existing pgvector rule).
* Embeddings are local-only; no provider adapter is approved yet.

## PR bases

A session binds to the commit it started from and the base it would merge
into. Base resolution: explicit `--base`, else `origin/HEAD`, else `main`,
else `master`. `fetch_pull_request()` (explicit, read-only `gh pr view`) adds
the PR number, head, and base; `resolve_stack()` orders stacked PRs bottom to
top and stops on cycles. Creating or updating a PR is a brokered, approved
capability executed on the host, never inside a sandbox.

## herdr interop (optional, never a dependency)

herdr is a terminal workspace manager with a persistent server and a socket
API. Relevant, verified from the installed binary:

* `AgentStatus` = `idle | working | blocked | done | unknown`.
* `worktree.create` accepts `base` and `branch`.
* `workspace.report_metadata` accepts up to 16 string tokens with a TTL;
  `pane.report_agent` lets an external process report an agent's state.

Planned mapping from Odessus session states: `queued`/`running` → `working`,
`approval_pending` → `blocked`, `completed` → `done`, `failed`/`cancelled`/
`expired` → `done` with a failure token, otherwise `unknown`. A herdr pane runs
in the user's own terminal, so anything started there is `trusted_host`, never
isolated. Licensing is unresolved (the site says Apache 2.0; a package listing
shows AGPL-3.0 for an early crate), so Odessus talks to the CLI/socket only and
copies no herdr code.

## T3 Code interop

T3 Code owns provider processes, git, and terminals behind a versioned RPC.
Odessus keeps its own control plane and does not embed T3. Ideas adopted into
the plan: hidden-ref checkpoints (`refs/odessus/checkpoints/<session>`) so
captures never add commits to the user's branch, a post-run PR sync step, and
multi-PR links per session. A later MCP/ACP surface can let T3 drive Odessus.

## Phase 0 findings (sbx v0.53.0, read from `--help` on 2026-11-13)

Answered without signing in:

* `sbx exec` starts a stopped sandbox, propagates the command's exit status,
  returns 125 when sbx could not run the command and 127 for a missing command,
  and has `-w/--workdir`, `-u/--user`, `-e/--env`. Executor now uses `--workdir`
  (no `env -C`) and reports 125/127 distinctly.
* `sbx rm` asks for confirmation; `--force` skips it. Executor now forces
  removal (previously a hang/failed cleanup risk). Removal also deletes
  sandbox-scoped secrets and any host git remote it added; host-mount
  directories are kept.
* Global `--no-input` makes prompts fail instead of blocking; every executor
  call now passes it.
* `sbx ls` supports `--json`, `--format`, and `-q`.
* `sbx create AGENT|KIT [PATH...]` accepts `shell`; omitting PATH makes a
  mountless sandbox. Cloud sandboxes (`--cloud`) use separate policies and are
  out of scope.
* **A Docker sign-in is required**: `sbx ls` fails with `not signed in to
  Docker` until `sbx login`. This is an operator action Odessus must not take.

Still unknown (need sign-in):

1. Format of `sbx policy ls` / `inspect` / `check` (the parser fails closed).
2. Whether rules can be scoped to one sandbox and applied at create time.
3. Whether a sandbox can be created with no network.
4. Whether `create` accepts `--clone`; per-sandbox CPU/memory/disk limits.
5. Whether the workspace appears at the same absolute path in the guest.
6. Licence terms for commercial use of Docker Sandboxes.

## Non-goals

No cloud sandboxes, no `rea-agents`/vendor-binary analysis, no automatic PR
creation, no global `sbx` policy mutation, no herdr or T3 code embedded.
