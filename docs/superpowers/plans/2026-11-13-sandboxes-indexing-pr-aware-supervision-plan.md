# Implementation Plan: Sandboxes, Merkle Index, PR-Aware Sessions, herdr

**Date:** 2026-11-13
**Design:** `../specs/2026-11-13-sandboxes-indexing-pr-aware-supervision-design.md`
**Rule:** a phase is complete only with its acceptance check passing. Mocked
unit tests prove logic, not a runtime; items needing a real daemon or CLI say
so.

## Status at a glance

| Phase | Scope | Code | Real-runtime proof |
| --- | --- | --- | --- |
| 0 | `sbx` contract spike | n/a | **Pending (needs `sbx` installed)** |
| 1 | Container hardening | Done | **Proven 2026-11-13** on OrbStack (see Phase 1) |
| 2 | Git/PR-base awareness | Context + stack parsing done | n/a (local git is tested for real) |
| 3 | Merkle index | Tree, diff, simhash, chunks, filter done | n/a |
| 4 | `docker_sandbox` executor | Done, opt-in, fail-closed | **Pending Phase 0** |
| 5 | Agent CLI inside a sandbox | Not started | Pending Phase 0 |
| 6 | Persistence, herdr bridge | Not started | Pending |
| 7 | Retire Firecracker | Not started | Depends on 4 and 5 |
| 8 | Native macOS app (SwiftUI) | Read-only slice done | Probe proven against the real adapter |

Verification at close of this slice: `uv run --with pytest python -m pytest
tests -q` → **353 passed, 5 skipped** (was 277 passed). On this host
`odessus docker doctor` reports ready (OrbStack); `odessus sandbox doctor`
reports `not signed in to Docker`.

## Phase 0 — `sbx` contract spike (human action required)

Partly done 2026-11-13: `sbx` v0.53.0 is installed; help-derived answers are in
the spec's "Phase 0 findings" and already applied to the executor. **Blocked on
the operator running `sbx login`** (Odessus never signs in on your behalf).
Then record
the real answer to each unknown in the design spec, using a throwaway
directory. Acceptance: every unknown has a recorded command and output; the
policy parser and exec wrapper in `docker_sandbox_executor.py` are corrected to
match; a harmless command runs in a real sandbox and `sbx ls` shows no
leftover afterwards.

```bash
sbx policy init balanced      # only if no policy exists; this is operator-owned
sbx policy ls                 # capture the exact format
mkdir /tmp/odessus-spike && echo ok > /tmp/odessus-spike/f.txt
sbx create --name odessus-spike shell /tmp/odessus-spike
sbx exec --workdir /tmp/odessus-spike odessus-spike -- cat f.txt
echo "exit=$?"   # expect 0; 125/127 are sbx-specific
sbx policy --help; sbx policy ls; sbx policy check --help   # first sign-in-gated reads
sbx rm --force odessus-spike
```

## Phase 1 — Container hardening (done in code)

Done: task container now drops all capabilities, sets `no-new-privileges`,
limits CPU (`--cpus`, default 1), uses a read-only root filesystem with a
64 MB `/tmp` tmpfs unless the task declares `compiler` or `package_install`,
and supports an opt-in numeric `--user`.
**Proven 2026-11-13** (OrbStack, digest-pinned `ubuntu:24.04`, `odessus run
--exec`, network `none`, `scoped_write`): the guest ran as uid 0 with
`CapEff: 0000000000000000`, `touch /x` failed with `Read-only file system`,
DNS resolution failed (no network), a write to the read-write `/workspace`
mount **succeeded** under `--cap-drop ALL` (so no default `user` is needed on
OrbStack), `changes.json` recorded exactly `proof.txt` as added, cleanup was
`clean`, and no `odessus-*` container remained. Not covered: the allowlisted
path (needs an image with `curl` and the proxy binary) and Docker Desktop /
Linux hosts, where bind-mount ownership differs. Secrets still travel as
`--env`; the real fix is the `sbx` credential proxy in Phases 4/5.

## Phase 2 — Git and PR bases

Done: `git_context.py` (`inspect_git`, `parse_pull_request`, `resolve_stack`,
`fetch_pull_request`), recorded per session as `git_context.json`.
Remaining:

1. `--base <ref>` flag on `odessus run` / `agent run` and TUI display of base,
   merge-base and stack.
2. Patch export: `changes.patch` (bounded) from the Merkle diff plus
   `git diff <merge_base>` when the source is a repository; never auto-applied.
3. Hidden-ref checkpoints under `refs/odessus/checkpoints/<session>` in a
   scratch clone, never on the user's branch.
4. Brokered capability "open/update PR" executed on the host with explicit
   approval; post-run PR sync re-reading the linked PRs.
5. Control-store tables for session ↔ PR links (migration 10).
Acceptance: a session on a feature branch shows its base, merge-base and stack;
a stacked pair (A→main, B→A) resolves bottom to top against a real `gh` repo.

## Phase 3 — Merkle index

Done: `merkle.py` with domain-separated hashing, secret/VCS exclusion, subtree
diff, simhash, content-addressed chunks, possession filter.
Remaining:

1. Persist trees and chunk digests in PostgreSQL (new tables, migration 11);
   index a base commit's git tree once and each session as a delta.
2. Local embedding adapter behind explicit approval; embeddings keyed by chunk
   digest; nothing leaves the machine.
3. Seed a new worktree's index from the nearest simhash (threshold tuned on
   real repositories).
4. Retrieval API applying `possession_filter` before returning anything.
Acceptance: re-indexing after a one-file edit re-embeds only that file's
changed chunks; a stale or foreign result is dropped; secret-named files never
appear in the index.

## Phase 4 — `docker_sandbox` executor (done in code, unproven)

Done: `docker_sandbox_executor.py`, `BackendKind`/`IsolationMode`
`docker_sandbox`, routing, `odessus sandbox doctor`, opt-in registration.
Remaining: Phase 0 corrections; migration 12 adding `docker_sandbox` to the
`isolation_mode` CHECK constraint before sandbox sessions are persisted;
TUI `HostBackendMode` support.
Acceptance: opt-in `ODESSUS_DOCKER_SANDBOX_INTEGRATION=1` test runs a harmless
command, shows `isolation_mode: docker_sandbox` in evidence, and leaves no
sandbox behind; a wildcard global policy blocks the run.

## Phase 5 — Agent CLI inside a sandbox

`sbx` supports agents natively (`sbx run claude`, `sbx run codex`). Wrap that
as an isolated alternative to `trusted_host`: provider credentials via
`sbx secret set` (never Odessus), network via the verified allowlist, workspace
via the disposable copy or `--clone`, result returned as a patch against the
recorded base. Acceptance: one real agent turn, run with explicit operator
approval, edits only the copy and exports a patch; no host credential file is
readable from the guest.

## Phase 6 — Persistence and herdr bridge

1. Daemon so sessions survive TUI exit (herdr's core idea).
2. Optional `herdr_bridge`: if the herdr socket exists, report session state
   with the mapping in the spec and `workspace.report_metadata` tokens for
   branch and PR; absent socket is a silent no-op.
Acceptance: quitting the TUI does not stop a session; herdr shows blocked while
an approval is pending; nothing is reported as isolated unless it was.

## Phase 7 — Retire Firecracker

After Phases 4 and 5 are proven: drop `FIRECRACKER` from default routing and the
legacy fallback in `policy.decide`, then delete `firecracker_*`,
`microvm.py`, their tests and CLI commands in one reviewed change.
Acceptance: suite green without them; roadmap rows removed.

## Phase 8 — Native macOS app (SwiftUI)

Done (`odessus-app/`, Swift 6, macOS 14+): `OdessusKit` (bounded JSON-lines
client for protocol v1, typed models, honest isolation labels, launcher that
trusts only absolute paths), the SwiftUI `Odessus.app` (Overview, Sessions,
Approvals with live polling and explicit Retry), a headless `odessus-probe`,
and `scripts/build-odessus-app.sh` (ad-hoc signed bundle in `dist/`).
It is a second client over the same stdio boundary as the TUI; it holds no
policy. Verified: 25 Swift tests; the probe spoke protocol v1 to the real
Python adapter; the bundle launches, starts the adapter, and leaves no orphan
after quit.
Remaining:

1. Actions with an explicit confirmation flow: approval decisions, session
   cancel, trusted-host launch (needs the acknowledgement UX, not just buttons).
2. Live output viewer over `read_session_output` with cursors.
3. Show `git_context.json` / `changes.json` per session and the PR stack.
4. Developer-ID signing + notarization (currently ad-hoc, local only).
5. Visual verification: a screenshot was not captured (Screen Recording
   permission was not granted); eyeball the first launch.
Acceptance: an approval can be granted and denied from the app with the same
audit evidence as the TUI, and the app never labels a non-isolated session as
isolated (unit-tested in `IsolationLabelTests`).

## Risks

* `sbx` is a closed product with a global policy and root-capable guest; treat
  it as medium-strength until Phase 0/5 evidence says otherwise.
* Policy parsing is a heuristic until Phase 0; it fails closed.
* herdr licence is unresolved; interop is socket/CLI only.
