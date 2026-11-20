# Pickup — local-only sandbox backends / Docker egress / Apple VM executor

## 2026-11-13 update — Docker Sandboxes, Merkle evidence, PR bases

Read first: `plans/2026-11-13-sandboxes-indexing-pr-aware-supervision-plan.md`.

- Added (uncommitted): `merkle.py`, `git_context.py`, `docker_sandbox_executor.py`,
  `odessus sandbox doctor`, `docker_sandbox` enum/routing, container hardening
  (`--cap-drop ALL`, `no-new-privileges`, `--cpus`, read-only rootfs), session
  evidence `git_context.json` and `changes.json`.
- Suite: `353 passed, 5 skipped` (was 277) plus `25` Swift tests.
- **Proven for real:** hardened Docker container on OrbStack (Phase 1 in the
  plan). **Not yet proven:** `sbx` — v0.53.0 is installed but `sbx ls` says
  `not signed in to Docker`; run `sbx login`, then Phase 0.
- Native SwiftUI app added under `odessus-app/` (read-only). Build with
  `scripts/build-odessus-app.sh`; it was launched once and shut down without
  orphaning the adapter. PostgreSQL is not running, so it shows
  "control store unavailable" until `brew services start postgresql@17`.
- 2026-11-20: app UI redone as a Conductor/T3 Code-style three-pane shell
  (workspaces sidebar · tabbed session transcript with live output paging ·
  changes/details inspector). New read-only stdio method `session_evidence`
  (bounded `git_context.json` + `changes.json`). Managed control-plane
  sessions do not yet write those files, so the inspector shows "No change
  record" for them; the composer is disabled until a follow-up method exists.
  Ported two web designs natively (no React/web app in the repo): the
  "AI task list" as `TaskList.swift`, fed by `OdessusKit.SessionSteps`, which
  derives steps only from reported state; and the prompt composer's pill row
  (expanding "Open evidence" pill, isolation pill, disabled send).
- 2026-11-20 (later): app is now the operator harness. New-session page
  (project / agent / mode menus) replaces the sheet; launch, cancel, approval
  decisions, agent probe/connect/custom all wired; Settings window (Agents,
  Trust & safety, Control plane). Trusted-host acknowledgement: explicit
  checkbox + 1s arming, per app run, never persisted (a held key once granted
  it; fixed). Control plane: `session_launch` takes `stream: true` to use each
  CLI's JSON-lines mode (verified flags via --help); managed sessions now write
  git_context.json, changes.json, source_changes.json; the original-repo
  tripwire ignores git bookkeeping and .DS_Store but still watches
  .git/hooks and .git/config; `profiles` reports connected-but-missing
  executables as unavailable. Open question: headless agents auto-deny tool
  permissions (agy did); a per-launch permission mode needs a policy decision.
- 2026-11-20 (scope freeze): leaks fixed (structured redaction, secret-named
  files kept out of workspaces, trusted-host env allowlist +
  ODESSUS_TRUSTED_HOST_ENV_ALLOW); events.jsonl hash-chained with artifact
  digests (`odessus evidence verify`); `odessus doctor`; Firecracker removed
  from routing (default unprobed backend is Docker); README pitch; router
  wording "Router suggests … policy decides where it runs". Interactive
  terminals: control-plane PTY (`pty_process.py`, `terminal_read/write/resize`,
  `interactive: true` launches, `terminal.json` evidence), SwiftTerm pane in
  the app; trusted host only.
- Docker proof: image `odessus-claude-agent:proof` (docker/claude-agent),
  proxy built; egress proven (api.anthropic.com reachable via CONNECT, others
  403, direct blocked). **Proven 2026-11-20:** Claude Code ran inside the
  container with only api.anthropic.com:443 allowed and the OAuth token
  injected from the secret store; the token value appears in no evidence file;
  evidence verifies intact. Recording: `docs/proof/docker-egress-claude.typescript`
  (replay with `script -p`), plain log alongside.
- 2026-11-20 (later): multi-agent terminal sessions (herdr-style panes in one
  shared working copy: `session_add_agent/close_agent/panes`, per-pane
  transcripts, `panes.json`); isolated Docker launches from the app
  (`isolation: "docker"` supervises the proven `odessus run` path; containers
  and networks labelled `odessus.session=<id>` for cancel cleanup;
  `isolation_options`, `container_runtime`, `runtime_start`); runtime detection
  tries every Docker context; SwiftTerm misread `CSI > 4;2 m` as underline,
  filtered in `TerminalOutputFilter`; keyboard shortcuts (⌘/); sidebar titles,
  times and hover menus. Next: persistent session daemon; container images
  for agents other than claude; interactive terminals inside containers.
- Next human action: install `sbx` and run Phase 0 of the plan; the policy
  parser and exec wrapper are guesses until then and fail closed.
- Deliberately not done: no vendor binary was decompiled (Cursor's Merkle
  design is implemented from its blog post); `rea-agents` was installed for
  Claude Code but not used on this work; Firecracker is untouched.

---

## Current status

Last verified: **2026-09-19**.

- The Apple VM implementation is in commit `d6fe62b`; its approved design
  predecessor is `25558af`.
- The follow-on Docker allowlisted-egress implementation is currently in the
  working tree; no follow-on commit has been created.
- The host is macOS arm64 and `apple_virtualization_doctor` reports framework
  capability separately from executor readiness.
- The previous verification found OrbStack through the explicit context; the
  resumed-session probe now reports no reachable Docker-compatible daemon. No
  global Docker context is changed.
- `network: allowlisted` now requires an exact non-empty destination list and
  a local static proxy. The task container uses an internal network; it never
  receives direct bridge access.
- The Apple executor is currently unavailable because these environment-owned
  inputs are not configured: `ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR`,
  `ODESSUS_APPLE_VIRTUALIZATION_KERNEL`, and
  `ODESSUS_APPLE_VIRTUALIZATION_ROOTFS`.
- No VM, SSH connection, cloud endpoint, or guest network device is started by
  the doctor or TUI readiness probe.
- A basic real-agent CLI path is now available as `odessus agent run`: it probes
  the installed executable, uses a known headless argv template (or an explicit
  custom template), launches through the existing trusted-host supervisor,
  streams bounded output, and returns evidence. This is the shortest path to a
  non-fixture demo; it remains explicitly `trusted_host`, not isolation.

## Completed

- Typed Apple VM configuration and environment loading with absolute-path,
  resource, asset, entitlement, and readability checks.
- Shared `host_backend()` readiness consumed by the CLI, local backend doctor,
  stdio overview, and TUI state.
- Signed Swift Package helper under `apple-virtualization-helper/` owning the
  Virtualization.framework VM lifecycle, virtio-fs, AF_VSOCK, and no-network
  configuration.
- Dependency-free Linux arm64 guest agent under `guest-agent/`; it validates
  bounded JSON frames and executes argv directly without a shell.
- Python `AppleVirtualizationExecutor` with per-session rootfs copying and
  hashing, bounded protocol exchange, checksum cross-checks, evidence, and
  owned-helper cleanup.
- High-sensitivity routing prefers `apple_virtualization`; an unavailable
  selected backend blocks rather than downgrading to Docker or trusted host.
- `SessionRunner` propagates backend cleanup failures as
  `cleanup_status: "incomplete"` and does not claim a clean successful result.
- CLI flags `virtualization doctor --executor/--kernel/--rootfs`, local build
  scripts, an opt-in integration test, and operator/asset documentation.
- Typed Docker allowlist parsing, explicit image pinning, and `docker pin`
  without an implicit pull.
- A standard-library Go HTTP/HTTPS CONNECT egress proxy, static arm64 build
  script, internal Docker network/gateway lifecycle, proxy environment
  hardening, evidence, cleanup failure reporting, and opt-in integration
  coverage.
- Headless launch templates for `pi`, `opencode`, `codex`, `claude`, `agy`, and
  `gemini`; legacy stored generic templates are upgraded only for those known
  profiles. Unlisted CLIs use the CLI runner's explicit tokenized template.
- Reproducible OrbStack ARM64 asset generation: Ubuntu kernel EFI/PE
  normalization, initrd export, virtio-vsock/virtio-fs rootfs setup, signed
  helper/guest export, SHA-256 manifest, and doctor output.
- Phase 1 TUI operator surface: typed approval queue decisions, local
  extension manifest registry, persisted custom executable profiles, and
  explicit unavailable/empty states.

## Verification evidence

- Python: `259 passed, 5 skipped, 6 subtests passed` with
  `uv run --with pytest python -m pytest tests -q`.
- Previous Docker doctor verification found OrbStack through the explicit
  context; the fresh resumed-session `docker doctor --json` is blocked with
  `no reachable Docker-compatible daemon`. No image pull was attempted.
- Egress proxy: Go tests/vet pass; the local build produces a statically linked
  Linux aarch64 executable at `dist/odessus-egress-proxy`.
- TUI: typecheck green and `27 pass, 0 fail` with `bun test` (the existing
  renderer tests still emit React `act(...)` warnings).
- Agent CLI: installed `codex 0.147.0`, `claude 2.1.269`, `opencode 1.18.26`,
  `pi 0.85.1`, `agy 1.2.0`, and `gemini 0.46.0` all pass their version probes;
  the no-acknowledgement run is correctly blocked before process launch. No
  provider/model turn was started during verification.
- Swift: 9 package tests and debug/release builds pass; the release helper is
  ad-hoc signed and its `com.apple.security.virtualization` entitlement was
  verified with `codesign`.
- Apple assets: `scripts/build-apple-assets.sh --auto-start-orbstack --force`
  completed to `dist/apple-virtualization-generated`; the signed helper passed
  `scripts/verify-apple-virtualization-helper.sh`, including the real VM test
  (`1 passed`) and clean guest shutdown.
- Guest agent: Go tests/vet and `GOOS=linux GOARCH=arm64 CGO_ENABLED=0` build
  pass.
- `uv lock --check`, shell syntax checks, and `git diff --check` pass.
- The disabled Apple integration test reports one named skip. The verification
  script preflight exits blocked when the three asset variables are absent.

## Remaining blockers

For a basic live-agent demo, the code path is no longer the blocker. The
operator still must explicitly run one locally authenticated CLI session; the
repository verification below uses a harmless local process and only probes the
installed agent versions, so it does not claim a paid/provider model turn.

The Phase 1 TUI operator surface is now wired through typed stdio: custom
absolute-path profiles, one-use approval decisions, and local skill/MCP manifest
registration. Provider authentication and extension application remain
explicitly unverified/adapter-gated.

The real Docker allowlisted lifecycle is **not proven**. The current Docker
daemon is unavailable and no approved image is materialized locally. Once the
operator restores the daemon, materialize a digest-pinned image and run the
opt-in test after building the proxy:

```bash
docker --context orbstack pull ubuntu:24.04
uv run odessus docker pin --image ubuntu:24.04 --json
scripts/build-docker-egress-proxy.sh
ODESSUS_DOCKER_INTEGRATION=1 \
  uv run --with pytest python -m pytest \
  tests/integration/test_docker_integration.py -q
```

The pull above is an explicit operator action; Odessus never performs it.

The real Apple VM lifecycle is now proven on this host with generated local
assets. A clean shell remains fail-closed until the operator sources the
explicit environment file:

```bash
source dist/apple-virtualization-generated/env
scripts/verify-apple-virtualization-helper.sh
```

The proof records a real guest command, empty `network_devices`, and clean
helper/rootfs cleanup. No provider/model turn was started.

## Deferred boundaries

- No remote/cloud sandbox, SSH transport, provider authentication, or host
  subprocess fallback.
- No Hyper-V/WSL2 executor and no new Firecracker work.
- Provider authentication, extension promotion/application, and non-Phase-1
  execution targets remain separate roadmap items.

See `docs/superpowers/specs/2026-09-16-local-docker-allowlisted-egress-design.md`,
`docs/superpowers/plans/2026-09-16-local-docker-allowlisted-egress-plan.md`,
`docs/superpowers/specs/2026-09-02-local-apple-virtualization-executor.md`,
`docs/superpowers/plans/2026-09-02-local-apple-virtualization-executor-plan.md`,
`docs/apple-virtualization-assets.md`, and
`docs/phase-1-operator-guide.md` for the contracts and operator workflow.
