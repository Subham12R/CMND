# Odessus Container Tier & Remote Firecracker Design Addendum

**Date:** 2026-08-24
**Status:** Approved direction (user decisions recorded)
**Parent:** `2026-08-14-odessus-runtime-routing-design.md`

## Goal

Scale isolation strength with task sensitivity while keeping execution
local-first, adding two Tier-2 backends behind the unchanged policy boundary:

1. **`DockerExecutor`** — local container isolation; the default Tier-2
   workhorse that works on macOS today.
2. **Remote Firecracker** — the existing Firecracker lifecycle executed on a
   user-operated Linux host reached over SSH (beta: Contabo VPS; second host:
   private server, later).

## Decisions recorded (user, 2026-08-24)

- Three-place architecture: WASM (local) → Docker (local) → Firecracker
  (user-owned Linux hosts). No third-party cloud sandboxes.
- User data must not leave the machine for Tier-1/Tier-2a workloads.
- Beta hardware: user's Contabo VPS for the first real-microVM proofs.

## Backend selection within Tier 2

Tier assignment itself is unchanged (shell / native processes / compiler /
package install / agent CLI / full workspace / allowlisted network ⇒ Tier 2).
Given a Tier-2 decision, the runner selects a backend:

1. `sensitivity == high` or explicit strong-isolation requirement →
   **firecracker** preferred; if no Firecracker host is configured/available
   ⇒ **blocked**, never downgraded to Docker (rule 6 applies to *backend*
   substitution too).
2. Otherwise **docker** if the daemon is reachable.
3. Else firecracker attempt, else blocked with named reasons.

Every outcome records which backends were considered and why the chosen one
won — reasons stay explainable and replayable.

## Evidence honesty (extends parent-spec acceptance rules)

- New `isolation_mode` value: `"docker"`, alongside `"firecracker"` /
  `"wasmtime"` / `"unavailable"`.
- A container is never labeled a microVM; absence of Docker/Firecracker is
  reported truthfully (`odessus docker doctor`).

## Docker contract

- Image: configurable, default `ubuntu:24.04` (pin by digest once stable).
- Resources: `--memory` (from `max_memory_mb`), `--cpus`, `--pids-limit`;
  workspace bind-mounted per `filesystem` capability (read-only vs scoped).
- Network: `--network none` by default; bridge only when `network ==
  allowlisted`; unrestricted stays policy-blocked.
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

## Remote Firecracker (beta: Contabo VPS)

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
- [ ] Remote boot+shutdown proof recorded against the Contabo VPS.
