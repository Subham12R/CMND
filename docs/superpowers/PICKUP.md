# Pickup — local-only sandbox backends / Docker egress / Apple VM executor

## Current status

Last verified: **2026-09-16**.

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

## Verification evidence

- Python: `243 passed, 5 skipped` with
  `uv run --with pytest python -m pytest tests -q`.
- Previous Docker doctor verification found OrbStack through the explicit
  context; the fresh resumed-session `docker doctor --json` is blocked with
  `no reachable Docker-compatible daemon`. No image pull was attempted.
- Egress proxy: Go tests/vet pass; the local build produces a statically linked
  Linux aarch64 executable at `dist/odessus-egress-proxy`.
- TUI: typecheck green and `22 pass, 0 fail` with `bun test`.
- Swift: 9 package tests and debug/release builds pass; the release helper is
  ad-hoc signed and its `com.apple.security.virtualization` entitlement was
  verified with `codesign`.
- Guest agent: Go tests/vet and `GOOS=linux GOARCH=arm64 CGO_ENABLED=0` build
  pass.
- `uv lock --check`, shell syntax checks, and `git diff --check` pass.
- The disabled Apple integration test reports one named skip. The verification
  script preflight exits blocked when the three asset variables are absent.

## Remaining blockers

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

The real Apple VM lifecycle is **not proven**. Supply a local ARM64 Linux kernel and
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
- Provider authentication, extension promotion, and unrelated Phase 1
  control-plane work remain separate roadmap items.

See `docs/superpowers/specs/2026-09-16-local-docker-allowlisted-egress-design.md`,
`docs/superpowers/plans/2026-09-16-local-docker-allowlisted-egress-plan.md`,
`docs/superpowers/specs/2026-09-02-local-apple-virtualization-executor.md`,
`docs/superpowers/plans/2026-09-02-local-apple-virtualization-executor-plan.md`,
`docs/apple-virtualization-assets.md`, and
`docs/phase-1-operator-guide.md` for the contracts and operator workflow.
