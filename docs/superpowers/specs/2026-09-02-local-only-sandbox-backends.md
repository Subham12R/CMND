# Odessus Local-Only Sandbox Backends Spec

**Date:** 2026-09-02
**Status:** Proposed
**Parent:** `2026-08-24-container-tier-and-remote-firecracker-addendum.md`
**Research:** `../../research/2026-09-02-local-sandbox-backends.md`

## Goal

Every Tier-2 execution backend runs on the operator's own machine. No execution
is routed to a provider cloud sandbox endpoint (Claude Code cloud sandboxes,
Antigravity `environment="remote"` sandboxes, or any third-party cloud VM
service). Provider model inference remains an inherent, out-of-scope exception:
prompt/response traffic to the agent's model API is not sandbox execution.

Research (2026-09-02) confirmed all three host backends are first-party,
documented paths:

| Host | Backend | Isolation mode | Hard requirement |
| --- | --- | --- | --- |
| Linux + KVM | Firecracker + `jailer` | `firecracker` | read/write `/dev/kvm`; x86_64/aarch64; kernel+rootfs assets |
| macOS arm64 | Virtualization.framework | `apple_virtualization` | `com.apple.security.virtualization` entitlement; framework present; executor binary |
| Windows 10/11 Pro/Enterprise | Hyper-V gen-2 VM | `hyperv` (new) | SLAT; VT-c; 4 GB RAM; Hyper-V optional feature enabled |
| Windows fallback (optional, env-dependent) | WSL2 nested KVM | `wsl2` (new) | `nestedVirtualization=true`; `/dev/kvm` visible inside WSL2; unreliable on some Windows 10 builds |

## Decisions

1. **Local-only is a policy invariant.** The runner never selects a backend
   that executes off-machine. This extends the existing "No third-party cloud
   sandboxes" decision from the parent addendum to cover first-party provider
   cloud sandboxes as well.
2. **Host detection is one shared probe.** A single pure function,
   `host_backend()`, reports the best local backend for the current host plus
   reasons, using the same pattern as `apple_virtualization_doctor()`
   (`server/odessus/apple_virtualization.py`). Doctor commands, the control
   plane, and the TUI readiness view all consume it; no duplicated platform
   checks.
3. **Isolation-mode vocabulary gains `hyperv` and `wsl2`.** Update
   `IsolationMode` (`server/odessus/models.py`), the sessions CHECK constraint
   and its migration (`server/odessus/control_store.py`), and evidence docs.
   Unknown modes remain impossible at the database.
4. **Backend preference order (unchanged policy, extended).** High sensitivity
   picks the strongest available local backend: `apple_virtualization` →
   `firecracker` → `hyperv`; otherwise blocked, never downgraded to `docker`
   (parent rule 6). Normal Tier-2 order: `docker` → next available VM backend
   → blocked with named reasons.
5. **Windows is a later phase.** Detection and vocabulary land first; the
   Hyper-V executor and `wsl2` doctor are a later milestone. Phase 1 scope
   (macOS-only) is unchanged.
6. **Evidence honesty preserved.** A VM is only labeled with the mode of the
   backend that actually ran it. `hyperv`/`wsl2` readiness is reported
   truthfully even when the host cannot provide it (mirrors `odessus docker
   doctor`).

## Detection contract

`host_backend()` returns a frozen report:

```text
HostBackendReport:
  mode: IsolationMode | None        # firecracker | apple_virtualization | hyperv | docker
  host_system: str                  # "Linux" | "Darwin" | "Windows" | ...
  architecture: str
  ready: bool                       # backend usable right now, or None if unsupported host
  issues: tuple[str, ...]           # named reasons, replayable in evidence
```

Probes, per host (all cheap, deterministic, no side effects):

- **Linux:** `os.path.exists("/dev/kvm")` and read/write access; Firecracker
  binary/kernel/rootfs present (`ODESSUS_FIRECRACKER_*`, existing
  `FirecrackerConfig` path).
- **macOS:** existing `apple_virtualization_doctor()`; extended with the
  entitlement check for the host-capable leg.
- **Windows:** OS edition (Pro/Enterprise), Hyper-V feature state
  (`Get-WindowsOptionalFeature` / `Get-CimInstance Win32_ComputerSystem`),
  SLAT/virtualization-firmware-enabled via `Get-ComputerInfo` or
  `systeminfo`; `wsl2` via `wsl --status` + `nestedVirtualization` detection.

No network calls, no cloud probes, no provider APIs.

## Execution contract (later milestones)

- **Hyper-V:** PowerShell (`New-VM`/`Start-VM`/`Set-VMProcessor`), gen-2,
  UEFI, Linux guest with integration services; session VM named
  `odessus-<session_id>`, removed on cleanup; failed removal ⇒
  `cleanup_status: "incomplete"` (existing session semantics). Guest command
  transport: SSH or PowerShell Direct, decided at executor milestone.
- **WSL2:** declared optional; only selected when `/dev/kvm` is verified
  inside the distro, else `wsl2` is reported unavailable and Hyper-V is
  preferred.
- **Firecracker (Linux):** retained executor promoted to primary on Linux;
  production path via `jailer` per Firecracker docs.

## Acceptance checklist additions

- [ ] `host_backend()` returns `firecracker` on a Linux/KVM host and the
      `hyperv` candidate (with reasons) on a Windows Pro host; never a cloud
      mode.
- [ ] `IsolationMode` and the DB CHECK constraint accept `hyperv`/`wsl2`;
      a session can be recorded with either mode.
- [ ] `odessus virtualization doctor` (or equivalent) reports each backend's
      readiness truthfully, including entitlement and `/dev/kvm` failures.
- [ ] High-sensitivity task with only Docker available ⇒ blocked with reason
      (unchanged, still passing).
- [ ] No code path can select a cloud sandbox endpoint (policy block +
      absence of any cloud executor class).
- [ ] Windows detection unit tests run on the macOS/Linux CI using injected
      fake probes (no Windows host required for automated verification).

## Sources

Research note with full citations:
`docs/research/2026-09-02-local-sandbox-backends.md` (Firecracker
getting-started, Apple Virtualization docs, Microsoft Hyper-V install docs,
Anthropic Usage Policy, Claude Code self-hosted environments, Gemini API
Antigravity agent).