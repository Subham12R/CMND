# Research: Local-only Tier-2 sandbox backends (Firecracker / Virtualization.framework / Hyper-V) vs cloud VM endpoints

Date: 2026-09-02. Question: can Odessus's Tier-2 sandbox run fully local on every host OS —
Linux → Firecracker, macOS → Virtualization.framework, Windows → Hyper-V — instead of
routing sandbox execution through a provider cloud endpoint (Claude Code cloud sandboxes,
Antigravity `environment="remote"` sandboxes)? Driver: keep credentials/workspace local and
avoid account-ban risk.

**Answer: yes, all three backends are first-party, documented paths. Local-only execution is
implementable today on Linux, macOS, and Windows (with edition caveats). The "ban" concern is
not backed by any primary source; what IS documented is that cloud endpoints move your repo,
secrets, and tool execution to provider infrastructure.**

Note: this research ran inline (no background-agent tool available in this session) against
primary sources only. Every claim below cites its owning source.

---

## 1. Linux host → Firecracker directly — supported

- Firecracker "requires the KVM Linux kernel module to perform its virtualization and emulation
  tasks" and requires read/write access to `/dev/kvm` — i.e. a Linux host with KVM.
  Supports **x86_64 and aarch64** Linux hosts/guests.
  — `docs/getting-started.md`, firecracker-microvm/firecracker (repo HEAD, v1.16.x):
  https://github.com/firecracker-microvm/firecracker/blob/HEAD/docs/getting-started.md
- Production use is via the `jailer` binary for execution-jail isolation
  — `docs/prod-host-setup.md`: https://github.com/firecracker-microvm/firecracker/blob/main/docs/prod-host-setup.md
- Host/guest kernel version coupling is a documented support policy
  — `docs/kernel-policy.md`: https://github.com/firecracker-microvm/firecracker/blob/v1.16.0/docs/kernel-policy.md

Implication: on Linux, Firecracker is a direct backend. No cloud involved. This matches Odessus's
existing "Firecracker remains a later Linux/KVM backend. No third-party cloud sandboxes"
(2026-08-24 container-tier addendum).

## 2. macOS → Virtualization.framework — supported (already Odessus's execution target)

- "The Virtualization framework provides high-level APIs for creating and managing virtual
  machines (VM) on Apple silicon and Intel-based Mac computers. Use this framework to boot and
  run macOS or Linux-based operating systems... supports the Virtual I/O Device (VIRTIO)
  specification" — https://developer.apple.com/documentation/virtualization
- Linux guests: "Design and run custom Linux guests on Apple silicon or Intel-based Mac
  Computers"; an additive process: distribute + kernel + initrd/rootfs → instantiate → run.
  — https://developer.apple.com/documentation/virtualization/creating-and-running-a-linux-virtual-machine
- A process using the framework needs the `com.apple.security.virtualization` entitlement
  — https://developer.apple.com/documentation/virtualization/adding-the-virtualization-entitlement-to-your-project
- `VZVirtualMachineConfiguration` configures "the environment for a macOS or Linux VM"
  — https://developer.apple.com/documentation/virtualization/vzvirtualmachineconfiguration

Implication: ephemeral ARM64 Linux VMs on Apple silicon are the documented pattern — this is
already Odessus's `apple_virtualization` isolation mode. (x86_64 Linux guests on Apple silicon
would go through Rosetta; no need for the ARM64-typical Odessus workload.)

## 3. Windows → Hyper-V — supported, with edition constraints

- Client requirements: "Windows 10 (Pro or Enterprise), or Windows 11 (Pro or Enterprise); 64-bit
  Processor with Second Level Address Translation (SLAT); CPU support for VM Monitor Mode
  Extension (VT-c on Intel CPUs); Minimum of 4-GB memory." **Cannot** be installed on
  Windows 10/11 Home.
  — https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/get-started/install-hyper-v
- Linux guests on Hyper-V are supported (emulated or Hyper-V-specific devices; integration
  services) — https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/supported-linux-and-freebsd-virtual-machines-for-hyper-v-on-windows
- Caveat: Hyper-V's hypervisor conflicts with third-party hypervisors that use the same
  processor features (VMware Workstation, VirtualBox) — https://support.microsoft.com/help/3204980

WSL2 fallback (Firecracker under WSL2): `nestedVirtualization=true` in `.wslconfig` is the
documented switch (https://learn.microsoft.com/en-us/windows/wsl/wsl-config), and `/dev/kvm`
inside WSL2 works on capable hardware — but it is fragile in practice: silently disabled on some
Windows 10 builds (microsoft/WSL#40735, #13262, #11467: https://github.com/microsoft/WSL/issues/11467).
Treat WSL2+KVM as environment-dependent; Hyper-V gen-2 VM is the reliable Windows path.

Implication: Windows needs a new isolation-mode value (`hyperv` and/or `wsl2`); Firecracker
cannot run on Windows directly (KVM is Linux-only per §1).

## 4. The cloud-endpoint question: what the primary sources actually say

### 4a. Where cloud sandboxes execute

- Claude Code: "a cloud session is any session that runs somewhere other than the developer's
  machine... by default they execute on Anthropic's infrastructure." Terminal/IDE sessions
  "always run on the developer's own machine."
  — https://code.claude.com/docs/en/self-hosted-environments
- Anthropic separately ships **self-hosted environments** so "sessions execute inside your
  network": repository checkouts, build artifacts, and secrets stay on your machines; only the
  conversation (prompts, responses, tool results) goes to `api.anthropic.com` for inference.
  — same page.
  Consequence: if Odessus ran agents inside Anthropic's cloud sandbox endpoint, repo + secrets +
  tool execution would sit on Anthropic infrastructure. That is the real, documented trade-off —
  not a ToS violation.
- Antigravity agent (Gemini API): "A single API call gives you an agent that reasons, executes
  code, manages files, and browses the web inside your own secure Linux sandbox, **hosted by
  Google**"; `environment="remote"` provisions the sandbox.
  — https://ai.google.dev/gemini-api/docs/antigravity-agent

### 4b. Ban risk: no primary source supports "banned for using cloud sandboxes"

- Anthropic's Usage Policy prohibits harmful categories (weapons/CSAM/fraud/unauthorized
  access, "circumvent the guardrails or terms of other platforms", account-creation automation,
  model scraping, etc.). Enforcement is "throttle, suspend, or terminate." Nothing in it
  prohibits running Claude Code locally inside local VMs, and nothing prohibits using the
  first-party cloud sandbox feature as documented.
  — https://www.anthropic.com/legal/aup
- Cloud sessions are an officially documented, supported Anthropic feature (claude.ai/code,
  `claude --cloud`, self-hosted environments) — i.e. using them is intended usage, not a policy
  edge. Same for Antigravity's `environment="remote"`.
- Community reports of "bans for cloud sandbox usage" are not verifiable from primary sources.
  Marked **unverified**. What can be verified: cloud endpoints mean credentials/repo/tool
  execution transit provider infrastructure (4a), which is a data-plane/trust decision, not a
  documented ToS one.

### 4c. What "local" does and doesn't change

- Model **inference** always stays at the provider (Anthropic self-hosted docs: "Session content
  still goes to `api.anthropic.com` for model inference"; the runner's control plane is
  Anthropic-hosted too). Odessus local-only removes the *execution* data plane from the cloud —
  repo, secrets, tool runs stay local — but prompt/response traffic to the model API is inherent
  to using any connected agent CLI (Claude, Antigravity, Codex) at all.
- "Short-lived credentials for cloud sandboxes" (user's plan) becomes unnecessary: with local
  execution, the local agent CLI's existing auth is used in place; there is no remote sandbox
  that needs creds.

## 5. Bottom line for Odessus

| Host | Backend | Status | Notes |
|---|---|---|---|
| Linux | Firecracker + jailer | Supported | Needs `/dev/kvm`; x86_64 + aarch64 |
| macOS | Virtualization.framework | Supported | Already an execution target; needs the Virtualization entitlement; ARM64 Linux guest |
| Windows | Hyper-V (gen-2 VM) | Supported | Pro/Enterprise only, SLAT + VT-c, 4 GB RAM min; WSL2+KVM is env-dependent |
| Any | Cloud endpoint | Rejected | Matches existing "No third-party cloud sandboxes" addendum; avoids provider data plane |

Recommendation: keep the local-only architecture; add `hyperv` (and optionally `wsl2`) to the
isolation-mode vocabulary in `agent_schema.py`/`CONTEXT.md` when Windows support is scoped.
No ban-risk mitigations are actionable beyond what the local-only design already does.

## Sources

- Firecracker getting-started: https://github.com/firecracker-microvm/firecracker/blob/HEAD/docs/getting-started.md
- Firecracker prod-host-setup: https://github.com/firecracker-microvm/firecracker/blob/main/docs/prod-host-setup.md
- Firecracker kernel policy: https://github.com/firecracker-microvm/firecracker/blob/v1.16.0/docs/kernel-policy.md
- Apple Virtualization overview: https://developer.apple.com/documentation/virtualization
- Apple Linux VM guide: https://developer.apple.com/documentation/virtualization/creating-and-running-a-linux-virtual-machine
- Apple entitlement: https://developer.apple.com/documentation/virtualization/adding-the-virtualization-entitlement-to-your-project
- Hyper-V install + client requirements: https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/get-started/install-hyper-v
- Hyper-V Linux guests: https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/supported-linux-and-freebsd-virtual-machines-for-hyper-v-on-windows
- Claude Code self-hosted environments: https://code.claude.com/docs/en/self-hosted-environments
- Anthropic Usage Policy: https://www.anthropic.com/legal/aup
- Antigravity agent (Gemini API): https://ai.google.dev/gemini-api/docs/antigravity-agent
- WSL2 nested virtualization issues: https://github.com/microsoft/WSL/issues/11467