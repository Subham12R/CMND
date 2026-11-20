# Odessus Deferred Work Roadmap

**Purpose:** preserve work intentionally outside the active phase. A phase is
not complete until its unresolved work is either accepted as a known risk or
recorded here with a status, dependency, and measurable acceptance check.

## Update rule

At every phase close:

1. Move unfinished but still desired work into the relevant item below, or add
a new item.
2. Record the source phase/spec and the reason it was deferred.
3. Replace vague statements with a dependency and an acceptance check.
4. Do not mark an item complete from a design claim; link the verification
command/evidence in its implementing phase.

## Scope freeze (2026-11-20)

Order of work until the proof point ships; nothing else starts before it:

1. **Prove one slice (done 2026-11-20, `docs/proof/`):** a real agent CLI inside the Docker allowlisted-egress
   path, only its provider endpoint allowed, its key injected from the secret
   store, evidence captured and verified, demo recorded.
2. **Fix the leaks (done 2026-11-20):** structured redaction before
   serialization, secret-named files excluded from workspace copies,
   environment allowlist for trusted-host children.
3. **Tamper-evident evidence (done 2026-11-20):** hash chain over
   `events.jsonl` with artifact digests; `odessus evidence verify`.

Paused or retired while frozen:

| Item | Status |
| --- | --- |
| Hyper-V / WSL2 execution | Paused |
| Firecracker (local, remote, guest channel, per-session rootfs) | Retired; code retained, unrouted |
| Merkle index persistence, embeddings, retrieval | Deferred until after step 1 |
| App write actions beyond launch/cancel/approve (e.g. extension promotion) | Deferred; step 3 is done, so launch/cancel/approve are allowed |
| Lighter MVP store (SQLite instead of PostgreSQL + pgvector) | Next after step 1; `odessus doctor` ships first to cut onboarding friction |

## Phase 1 exclusions and follow-on work

| Item | Status | Dependency | Acceptance check |
| --- | --- | --- | --- |
| Global extension promotion | Deferred | Phase 1 local manifests and per-profile adapters | An operator can review a diff, explicitly promote one versioned extension to a named global target, roll it back, and receive evidence; no unrelated profile changes. |
| Automated skill/MCP acquisition | Deferred | Trust/source policy, checksum/signature verification, package-install approval | Download/install source, digest, target profile changes, and rollback are individually approved and recorded; untrusted install scripts never run silently. |
| Provider-specific authentication status | Deferred | Verified provider CLI contracts and non-destructive probes | Profile UI distinguishes authenticated, unauthenticated, unavailable, and unknown without storing a credential or causing paid work. |
| Brokered capability tools | Deferred | Typed tool protocol and enforceable adapters | A child can request filesystem/network/package/secret capability and cannot perform the Odessus-mediated action until a scoped approval is granted. |
| Docker allowlisted egress | Implemented; real OrbStack proof pending | Local digest-pinned image, static proxy binary, and opt-in integration run | Docker reaches only exact named public destinations through the internal-network proxy; bridge networking alone is never labeled allowlisted. |
| pgvector embedding and retrieval adapter | Deferred | Phase 1 PostgreSQL+pgvector schema; explicit local/provider embedding design | Session summaries/extensions are indexed only by an approved embedding adapter; no vector query affects authorization or policy. |
| Desktop application | Read-only native SwiftUI slice implemented (`odessus-app/`); actions deferred | Stable Phase 1 control-plane interface | A desktop adapter uses the same control-plane calls as the TUI; it does not duplicate policy. |
| Linux and Windows support | Deferred | Platform-specific supervisor/recovery design | Process-group cancellation, pause/resume, state permissions, and integration proof pass per supported platform. |
| Apple Virtualization.framework executor | Active implementation; real proof pending | Apple Silicon macOS host, signed Swift helper, Linux arm64 guest agent, kernel/rootfs assets | A harmless command runs inside a real per-session ARM64 Linux VM; host capability and executor readiness are separate; cleanup evidence passes. |
| Docker Sandboxes (`sbx`) microVM backend | Implemented, opt-in, fail-closed; **unproven** | `sbx` installed and the Phase 0 contract spike | A harmless command runs in a real `docker_sandbox` session, evidence labels it `docker_sandbox`, a wildcard global policy blocks the run, and no sandbox remains. Plan: `plans/2026-11-13-sandboxes-indexing-pr-aware-supervision-plan.md`. |
| Git/PR-base session context | Context + stack parsing implemented | Patch export, `--base` flag, PR link tables | A session on a feature branch records base, merge-base and stack; a stacked pair resolves bottom to top against a real repository. |
| Merkle workspace index | Tree, diff, simhash, chunking, possession filter implemented | PostgreSQL persistence, approved local embedding adapter | Re-indexing after a one-file edit re-embeds only changed chunks; secret-named files never indexed; retrieval never authorizes. |
| herdr status bridge | Planned | Persistent session daemon | herdr shows `blocked` while an approval is pending; absent socket is a no-op; nothing non-isolated is reported isolated. |
| Remote Firecracker | Superseded by Docker Sandboxes plan; code retained until Phase 7 | Linux host with VMX/SVM and rw `/dev/kvm`; remote adapter design | A real host-key-pinned remote lifecycle proof records host identity/timing and never labels an unavailable host as a microVM. |
| Firecracker guest command channel | Superseded (retire with Firecracker) | Remote/local KVM proof, guest agent/vsock and artifact contract | A command runs inside a real microVM with bounded artifact exchange and no host-subprocess fallback. |
| Per-session Firecracker rootfs isolation | Superseded (retire with Firecracker) | Firecracker execution phase | Concurrent microVM sessions receive distinct writable rootfs copies; a template is never mounted writable by two sessions. |

## Current hardware decision

The Contabo VPS was checked on 2026-08-27 and lacks `/dev/kvm` plus exposed
VMX/SVM flags. Contabo confirmed that its VPS plan cannot enable nested
virtualization. It is not a Firecracker target. Local strong isolation now
targets Apple Virtualization.framework on the user's Apple Silicon Mac mini.
Firecracker remains retained for a later genuine Linux/KVM host.

## Active Phase 1 prerequisites

- **Complete (2026-08-27):** PostgreSQL 17 with pgvector 0.8.6 runs through
  `~/.odessus/postgres-socket`; TCP is disabled and `CREATE EXTENSION vector`
  succeeded for the local `odessus` database.
- **Verified 2026-09-16:** OrbStack's explicit Docker context is running and
  `uv run odessus docker doctor --json` reports `runtime: orbstack`.
- **Pending:** No approved image is currently materialized locally
  (`ubuntu:24.04` is absent). Pin a locally materialized image and build the
  static proxy before the opt-in Docker allowlist proof. Odessus never pulls an
  image or changes the global context.
- Do not substitute either prerequisite with a cloud database, database TCP
  listener, unrestricted bridge networking, or a hidden image pull.

## Sources

- `specs/2026-08-27-trusted-host-control-plane-mvp.md`
- `specs/2026-09-16-local-docker-allowlisted-egress-design.md`
- `phases/2026-08-27-phase-1-trusted-host-tui-mvp.md`
- `specs/2026-08-24-container-tier-and-remote-firecracker-addendum.md`
- `specs/2026-11-13-sandboxes-indexing-pr-aware-supervision-design.md`
- `plans/2026-11-13-sandboxes-indexing-pr-aware-supervision-plan.md`
