# Pickup — local-only sandbox backends / Apple VM executor

## Current status

Last verified: **2026-09-02**.

- The approved Apple VM spec is committed as `25558af`.
- The implementation worktree remains dirty. Existing staged test moves and
  unrelated edits are preserved; no implementation commit was created.
- The host is macOS arm64 and `apple_virtualization_doctor` reports framework
  capability separately from executor readiness.
- The Apple executor is currently unavailable because these environment-owned
  inputs are not configured: `ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR`,
  `ODESSUS_APPLE_VIRTUALIZATION_KERNEL`, and
  `ODESSUS_APPLE_VIRTUALIZATION_ROOTFS`.
- No VM, SSH connection, cloud endpoint, or guest network device is started by
  the doctor or TUI readiness probe.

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

## Verification evidence

- Python: `228 passed, 3 skipped` with
  `uv run --with pytest python -m pytest tests -q`.
- TUI: typecheck green and `22 pass, 0 fail` with `bun test`.
- Swift: 9 package tests and debug/release builds pass; the release helper is
  ad-hoc signed and its `com.apple.security.virtualization` entitlement was
  verified with `codesign`.
- Guest agent: Go tests/vet and `GOOS=linux GOARCH=arm64 CGO_ENABLED=0` build
  pass.
- `uv lock --check`, shell syntax checks, and `git diff --check` pass.
- The disabled Apple integration test reports one named skip. The verification
  script preflight exits blocked when the three asset variables are absent.

## Remaining blocker

The real VM lifecycle is **not proven**. Supply a local ARM64 Linux kernel and
rootfs containing `/usr/local/bin/odessus-guest`, then run:

```bash
export ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR=/absolute/path/to/odessus-apple-vm
export ODESSUS_APPLE_VIRTUALIZATION_KERNEL=/absolute/path/to/Image
export ODESSUS_APPLE_VIRTUALIZATION_ROOTFS=/absolute/path/to/rootfs.ext4
ODESSUS_APPLE_VIRTUALIZATION_INTEGRATION=1 \
  scripts/verify-apple-virtualization-helper.sh
```

Do not download or substitute those assets. Keep the integration proof
skipped, rather than claiming VM execution, until it records a real guest
command, empty `network_devices`, and clean helper/rootfs cleanup.

## Deferred boundaries

- No remote/cloud sandbox, SSH transport, provider authentication, or host
  subprocess fallback.
- No Hyper-V/WSL2 executor and no new Firecracker work.
- Docker image registry and unrelated Phase 1 extension/control-plane work
  remain separate roadmap items.

See `docs/superpowers/specs/2026-09-02-local-apple-virtualization-executor.md`,
`docs/superpowers/plans/2026-09-02-local-apple-virtualization-executor-plan.md`,
`docs/apple-virtualization-assets.md`, and
`docs/phase-1-operator-guide.md` for the contracts and operator workflow.
