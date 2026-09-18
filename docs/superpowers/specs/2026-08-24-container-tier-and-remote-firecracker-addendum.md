# Odessus Container Tier & Remote Firecracker Design Addendum

**Date:** 2026-08-24
**Status:** Approved direction (user decisions recorded)
**Parent:** `2026-08-14-odessus-runtime-routing-design.md`

## MVP status update (2026-08-27)

This addendum remains the future isolation direction. Its remote-Firecracker
MVP assumption is superseded by
`2026-08-27-trusted-host-control-plane-mvp.md`: Phase 1 delivers a local macOS
OpenTUI React TUI and explicitly non-isolated trusted-host sessions first. The
Contabo VPS was verified without `/dev/kvm` or exposed VMX/SVM and cannot host
Firecracker on its current plan. Local strong isolation now targets Apple
Virtualization.framework on Apple Silicon; Firecracker remains retained for a
future genuine Linux/KVM host.

## Goal

Scale isolation strength with task sensitivity while keeping execution
local-first, adding two Tier-2 backends behind the unchanged policy boundary:

1. **`DockerExecutor`** — local container isolation through a running OrbStack
   context first, then another Docker-compatible daemon.
2. **Apple Virtualization.framework** — per-session lightweight ARM64 Linux VMs
   on the Apple Silicon Mac mini for local strong isolation.
3. **Remote Firecracker** — the existing Firecracker lifecycle retained for a
   user-operated Linux host reached over SSH (beta: Contabo VPS; second host:
   private server, later).

## Decisions recorded (user, 2026-08-24)

- Local architecture: WASM → OrbStack-first Docker → Apple
  Virtualization.framework, with trusted host as an explicit non-isolated mode.
  Firecracker remains a later Linux/KVM backend. No third-party cloud sandboxes.
- User data must not leave the machine for Tier-1/Tier-2a workloads.
- The Contabo VPS is unavailable for microVMs; Firecracker proof waits for a genuine Linux/KVM host.

## Backend selection within Tier 2

Tier assignment itself is unchanged (shell / native processes / compiler /
package install / agent CLI / full workspace / allowlisted network ⇒ Tier 2).
Given a Tier-2 decision, the runner selects a backend:

1. `sensitivity == high` or explicit strong-isolation requirement →
   **apple_virtualization** preferred when its executor is available, then
   retained **firecracker** on Linux/KVM; otherwise blocked, never downgraded
   to Docker (rule 6 applies to backend substitution too).
2. Otherwise **docker** if the daemon is reachable.
3. Else firecracker attempt, else blocked with named reasons.

Every outcome records which backends were considered and why the chosen one
won — reasons stay explainable and replayable.

## Evidence honesty (extends parent-spec acceptance rules)

- Isolation modes include `"docker"`, `"apple_virtualization"`, retained
  `"firecracker"`, `"wasmtime"`, and `"unavailable"`.
- A container is never labeled a microVM; absence of Docker/Firecracker is
  reported truthfully (`odessus docker doctor`).

## Docker contract

- Runtime: explicitly address a running `orbstack` context first without
  `docker context use`; fall back to the active Docker-compatible daemon.
- Image: configurable, default `ubuntu:24.04` (pin by digest once stable).
- Resources: `--memory` (from `max_memory_mb`), `--cpus`, `--pids-limit`;
  workspace bind-mounted per `filesystem` capability (read-only vs scoped).
- Network: `--network none` by default. `allowlisted` requests use the
  follow-on internal-network plus per-session proxy adapter documented in
  `2026-09-16-local-docker-allowlisted-egress-design.md`; incomplete
  enforcement stays blocked. Docker bridge alone is never called an
  allowlist. Unrestricted stays policy-blocked.
- Session: container name `odessus-<session_id>`; removed on cleanup;
  failed removal ⇒ `cleanup_status: "incomplete"` and result marked blocked
  (existing session semantics).
- Guest command transport (parent milestone five): `docker exec` replaces the
  custom vsock agent for the Docker tier.

## Secrets (aligned with 2026-08-24 auth discussion)

- Provider credentials live only in the user's local secret store; injected
  as env vars at container creation; never baked into images; scrubbed from
  all evidence artifacts.
- v2 hardening: scoped proxy tokens with per-session spend caps.

## Remote Firecracker (future Linux/KVM host; code retained)

- Control-plane authentication is SSH keys only; Odessus adds no account
  system.
- Config via environment: `ODESSUS_REMOTE_HOST` (SSH alias/host), assets
  (binary/kernel/rootfs) live server-side.
- Lifecycle commands stream over SSH; evidence records host identity and
  timing.

## Acceptance checklist additions

- [ ] Docker probe yields evidence labeled `isolation_mode: "docker"`.
- [ ] Network is unreachable inside the container by default.
- [ ] High-sensitivity task with only Docker available ⇒ blocked with reason.
- [ ] Original checkout hash unchanged after every Docker session.
- [ ] `odessus docker doctor` truthful when daemon missing/stopped.
- [ ] Apple Virtualization host/executor readiness is reported separately.
- [ ] A real ARM64 Linux VM fixture runs through Virtualization.framework.
- [ ] Remote boot+shutdown proof is recorded against a genuine Linux/KVM host.
