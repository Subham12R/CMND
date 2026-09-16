# Plan — Local-Only Sandbox Backends

**Date:** 2026-09-02
**Spec:** `../specs/2026-09-02-local-only-sandbox-backends.md`
**Status:** Phase A implemented; Phases B and D remain deferred host-specific
milestones. Phase C is consumed through the shared probe. Windows and Linux/KVM
execution remain out of Phase 1 scope per
`2026-08-27-phase-1-trusted-host-tui-mvp.md`.

## Phase A — Shared host probe + isolation-mode vocabulary (land now)

Smallest coherent change; everything else consumes it.

1. `server/odessus/host_capabilities.py` (new, ~60 lines):
   `HostBackendReport` frozen dataclass + `host_backend()` pure probe with
   injectable checks (same style as `apple_virtualization_doctor`):
   - Linux: `/dev/kvm` exists + rw; `FirecrackerConfig` assets present.
   - Darwin: reuse `apple_virtualization_doctor()`.
   - Windows: injectable probe stubs (edition and Hyper-V feature checks);
     real PowerShell probes land in Phase D.
   - Returns named `issues`, never raises, no network.
2. `server/odessus/models.py`: add `HYPERV = "hyperv"` and `WSL2 = "wsl2"` to
   `IsolationMode`, retain matching local `BackendKind` values, and extend the
   deterministic VM preference order without adding a cloud backend.
3. `server/odessus/control_store.py`: extend the two CHECK constraint
   statements (create + migration) with `'hyperv', 'wsl2'` — same pattern as
   the existing `apple_virtualization` migration at line ~136.
4. Wire into the existing doctors: `cli.py` `run_apple_virtualization_doctor`
   / microVM doctor paths call `host_backend()` so the same report feeds
   evidence; expose it through the control-plane overview for TUI readiness.
5. Tests: `tests/unit/test_host_capabilities.py` — Linux+KVM→firecracker,
   Darwin→apple_virtualization, Windows→hyperv-with-reasons, no /dev/kvm→
   renamed issues; DB constraint accepts new modes.

**Acceptance (Phase A):** `host_backend()` under pytest with injected probes
returns the per-OS modes from the spec matrix; `IsolationMode` and DB CHECK
accept `hyperv`/`wsl2`; existing Docker/trusted-host tests still green. Met by
`tests/unit/test_host_capabilities.py` and the full Python/TUI checks.

## Phase B — Linux/KVM: promote retained Firecracker executor

Existing assets already in repo: `FirecrackerExecutor`,
`FirecrackerConfig` + `doctor()`, CLI microVM boot path using
`ODESSUS_FIRECRACKER_*` env. Work:

1. Extend `doctor()` with `/dev/kvm` presence + rw check and `jailer` binary
   presence; record both in issues when missing.
2. Default to `jailer`-wrapped launch on the production path (per Firecracker
   prod-host-setup docs); keep raw launch behind a flag for tests.
3. Integration proof (requires a genuine Linux/KVM host — none in CI):
   record boot+shutdown evidence on a real host, mirroring the remote-Firecracker
   acceptance item from the parent addendum.

**Acceptance (Phase B):** doctor truthful when `/dev/kvm` or jailer missing;
boot proof recorded against a real Linux/KVM host.

## Phase C — macOS: no new backend work

Virtualization.framework readiness is already a Phase 1 deliverable
(`apple_virtualization_doctor` + readiness reporting). Only change: consume
`host_backend()` from Phase A. Entitlement check added to the host-capable
leg per spec.

**Acceptance (Phase C):** Phase 1 Apple Virtualization milestone passes with
the shared probe as the single readiness source.

## Phase D — Windows (later milestone, out of Phase 1)

1. Real probes: OS edition check, Hyper-V optional-feature state, SLAT/VM
   firmware flags via PowerShell; `wsl2` doctor via `wsl --status` +
   `/dev/kvm` check inside the distro.
2. `HyperVExecutor`: gen-2 VM lifecycle through PowerShell
   (`New-VM`/`Start-VM`/`Set-VMProcessor`), session-named VM, cleanup with
   incomplete status on failure; Linux guest + integration services. Choose
   guest command transport (SSH or PowerShell Direct) at this milestone; it is
   intentionally not part of Phase A detection.
3. `wsl2` executor only if `/dev/kvm` verified inside the distro; otherwise
   reported unavailable (Hyper-V preferred).
4. Windows CI target or documented manual verification matrix.

**Acceptance (Phase D):** `odessus virtualization doctor` truthful on
Windows Home (blocked with reasons) and Pro (backend ready); a Hyper-V
Linux VM session records `isolation_mode: "hyperv"` with evidence.

## Sequencing note

Phases A and C are independent of B/D and land on the current macOS
codebase. B needs a Linux/KVM host for its final proof; D needs a Windows
Pro host. Neither blocks A/C. Cloud-endpoint prohibition is enforced by
policy + absence of cloud executor classes; no additional code path exists
that could select one.