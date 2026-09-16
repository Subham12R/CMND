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

## Phase 1 exclusions and follow-on work

| Item | Status | Dependency | Acceptance check |
| --- | --- | --- | --- |
| Global extension promotion | Deferred | Phase 1 local manifests and per-profile adapters | An operator can review a diff, explicitly promote one versioned extension to a named global target, roll it back, and receive evidence; no unrelated profile changes. |
| Automated skill/MCP acquisition | Deferred | Trust/source policy, checksum/signature verification, package-install approval | Download/install source, digest, target profile changes, and rollback are individually approved and recorded; untrusted install scripts never run silently. |
| Provider-specific authentication status | Deferred | Verified provider CLI contracts and non-destructive probes | Profile UI distinguishes authenticated, unauthenticated, unavailable, and unknown without storing a credential or causing paid work. |
| Brokered capability tools | Deferred | Typed tool protocol and enforceable adapters | A child can request filesystem/network/package/secret capability and cannot perform the Odessus-mediated action until a scoped approval is granted. |
| Docker allowlisted egress | Deferred | Enforcing proxy/firewall design | Docker reaches only named allowed destinations; bridge networking alone is never labeled allowlisted. |
| pgvector embedding and retrieval adapter | Deferred | Phase 1 PostgreSQL+pgvector schema; explicit local/provider embedding design | Session summaries/extensions are indexed only by an approved embedding adapter; no vector query affects authorization or policy. |
| Desktop application | Deferred | Stable Phase 1 control-plane interface | A desktop adapter uses the same control-plane calls as the TUI; it does not duplicate policy. |
| Linux and Windows support | Deferred | Platform-specific supervisor/recovery design | Process-group cancellation, pause/resume, state permissions, and integration proof pass per supported platform. |
| Apple Virtualization.framework executor | Active implementation; real proof pending | Apple Silicon macOS host, signed Swift helper, Linux arm64 guest agent, kernel/rootfs assets | A harmless command runs inside a real per-session ARM64 Linux VM; host capability and executor readiness are separate; cleanup evidence passes. |
| Remote Firecracker | Deferred, code retained | Linux host with VMX/SVM and rw `/dev/kvm`; remote adapter design | A real host-key-pinned remote lifecycle proof records host identity/timing and never labels an unavailable host as a microVM. |
| Firecracker guest command channel | Deferred | Remote/local KVM proof, guest agent/vsock and artifact contract | A command runs inside a real microVM with bounded artifact exchange and no host-subprocess fallback. |
| Per-session Firecracker rootfs isolation | Deferred | Firecracker execution phase | Concurrent microVM sessions receive distinct writable rootfs copies; a template is never mounted writable by two sessions. |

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
- **Pending:** OrbStack 2.2.3 is installed and its Docker context is active, but
  OrbStack is currently stopped. Start it and explicitly materialize an
  approved digest-pinned test image before the real Docker integration proof.
  A running OrbStack context is preferred; Docker Desktop/compatible daemons
  remain fallback without changing global context.
- Do not substitute either prerequisite with a cloud database, database TCP
  listener, or hidden image pull.

## Sources

- `specs/2026-08-27-trusted-host-control-plane-mvp.md`
- `phases/2026-08-27-phase-1-trusted-host-tui-mvp.md`
- `specs/2026-08-24-container-tier-and-remote-firecracker-addendum.md`
