# Local Apple Virtualization.framework Executor Design

**Date:** 2026-09-02  
**Status:** Approved direction; ready for implementation planning  
**Parent:** `2026-09-02-local-only-sandbox-backends.md`  
**Phase:** Phase 1 follow-on, macOS arm64 only

## Goal

Run a harmless Odessus operation inside a local ARM64 Linux VM backed by
Apple's Virtualization.framework, while preserving the existing deterministic
policy, disposable workspace, bounded evidence, and fail-closed behavior.

"Local" means the VM, helper, guest assets, workspace, and command transport
remain on the operator's Mac. Provider model traffic is out of scope and no
provider or third-party cloud VM endpoint is contacted.

## Non-goals

- No remote VM, SSH host, cloud sandbox, or cloud executor.
- No Hyper-V, WSL2, or new Firecracker work in this phase.
- No trusted-host fallback when the Apple VM backend is selected.
- No guest network interface or unrestricted host networking.
- No provider credential storage or provider authentication implementation.
- No claim that framework presence alone means VM execution is available.

## Decisions

1. **Native helper owns VM lifecycle.** A signed Swift executable is the only
   component that imports Virtualization.framework and creates a VM. Python
   owns policy, configuration validation, session directories, evidence, and
   the executor seam; it does not emulate the framework or run the guest
   command on the host.
2. **Guest transport is local AF_VSOCK.** The helper connects to a small guest
   agent over `VZVirtioSocketDevice`. SSH and a guest network device are not
   used. The helper's stdout is a host-control protocol only; protocol logs go
   to stderr.
3. **No VM network device.** The VM configuration contains no
   `VZVirtioNetworkDeviceConfiguration`. The only host/guest channels are the
   required virtio-fs workspace share and the virtio socket command channel.
4. **Assets are explicit and immutable.** The helper, ARM64 Linux kernel, and
   rootfs template are configured by named local paths. The template is never
   mounted writable by a session; each session receives its own writable copy.
5. **Pinned helper readiness.** `apple_virtualization_doctor()` reports
   framework capability separately from executor availability. Executor
   availability requires an absolute executable, the virtualization
   entitlement, a readable kernel, and a readable rootfs template.
6. **Selected backend is authoritative.** If policy selects
   `apple_virtualization` and the executor cannot run, the result is blocked
   with named reasons. The runner never silently changes the decision to
   Docker or trusted host.
7. **Bounded protocol and cleanup.** Every host request, guest response,
   stdout/stderr stream, command duration, and helper shutdown has a bound.
   Failed VM/helper cleanup records `cleanup_status: "incomplete"` and a
   successful result is not reported as clean.

## Components and boundaries

### Python configuration and readiness

`server/odessus/apple_virtualization.py` remains the single readiness source.
It gains a typed configuration loader for:

```text
ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR
ODESSUS_APPLE_VIRTUALIZATION_KERNEL
ODESSUS_APPLE_VIRTUALIZATION_ROOTFS
```

The loader rejects relative paths and missing files without launching anything.
The doctor keeps the existing injectable platform, framework, entitlement, and
path checks so all non-Mac test environments remain deterministic.

### Swift helper

Create a macOS-only Swift Package executable under
`apple-virtualization-helper/`. Its signed release binary receives only
argv/configuration values:

```text
odessus-apple-vm \
  --kernel <absolute-path> \
  --rootfs-template <absolute-path> \
  --workspace <absolute-path> \
  --rootfs-copy <absolute-path> \
  --memory-mib <positive-int> \
  --vcpus <positive-int> \
  --vsock-port <positive-int>
```

The helper must:

- validate that all paths are absolute and within the expected session inputs;
- create one ARM64 Linux `VZVirtualMachine` configuration;
- attach the session workspace through a tagged virtio-fs share with the
  requested read-only/read-write mode;
- attach the per-session rootfs copy and immutable kernel;
- omit all network devices;
- wait for the guest agent's AF_VSOCK readiness handshake;
- serve the bounded host-control protocol; and
- stop the VM on an explicit shutdown request, EOF, timeout, or signal.

The release build is signed with
`com.apple.security.virtualization` using the checked-in entitlement file.
Build output is environment-owned and is not committed as a binary.

### Guest agent

The ARM64 Linux rootfs fixture/build step installs a minimal `odessus-guest`
agent and starts it during guest boot. The agent listens only on the
Virtualization.framework virtio socket and accepts versioned JSON requests with
an argv array, working directory, timeout, and bounded output limits.

The agent executes argv directly; it never evaluates a shell string. A request
returns an exit code, bounded stdout/stderr, truncation flags, and a typed
failure. Malformed or oversized frames are rejected and do not execute.

### Python executor

Create `server/odessus/apple_virtualization_executor.py` implementing the
existing `Executor` protocol and an idempotent `close()` method. It consumes a
validated `AppleVirtualizationConfig`, `TaskRequirements`, and session
workspace. It supports the existing `INSPECT_FILE` and `RUN_COMMAND`
operations, using the same host-side checksum cross-check as the Docker
executor for file inspection.

The executor:

1. verifies readiness before creating a helper process;
2. copies the rootfs template into the session directory and verifies that the
   template was not opened writable by the guest;
3. launches the signed helper with argv only;
4. exchanges bounded JSON frames through the helper's stdin/stdout;
5. writes bounded/redacted evidence and records `isolation_mode:
   "apple_virtualization"`, helper path, asset digests, resource limits, and
   `network_devices: []`;
6. sends shutdown and waits a bounded interval in `close()`; and
7. reports helper/VM/guest failures as blocked or failed without host-command
   fallback.

### Session and policy integration

The CLI/session backend registry adds the Apple executor only when the shared
readiness report is ready and all explicit assets are configured. The existing
policy order remains unchanged:

- high sensitivity: Apple Virtualization, then retained Firecracker on a
  matching Linux/KVM host, otherwise blocked;
- ordinary Tier 2: Docker, then the next available local VM; and
- no remote/cloud backend is added.

The control plane and stdio overview continue to consume the shared readiness
report. TUI rendering may show the executor state and named degraded reasons,
but it does not select a backend or grant permissions.

## Evidence contract

A started session records at least:

```json
{
  "execution_mode": "isolated",
  "isolation_mode": "apple_virtualization",
  "helper": "/absolute/path/to/odessus-apple-vm",
  "kernel_sha256": "sha256:…",
  "rootfs_template_sha256": "sha256:…",
  "rootfs_copy_sha256": "sha256:…",
  "memory_mib": 512,
  "vcpus": 2,
  "network_devices": [],
  "workspace_mode": "ro",
  "cleanup_status": "clean"
}
```

Prompt text and secret values are never placed in helper arguments or default
evidence. Helper stderr and guest output are bounded and pass through the
existing evidence redaction boundary.

## Testing and proof

### Unit tests

- Doctor tests cover missing helper, missing entitlement, missing kernel,
  missing rootfs, unsupported host/architecture, and valid injected readiness.
- Python executor tests use a typed fake helper process and assert argv-only
  launch, no network-device configuration, frame-size/time bounds, rootfs
  copy isolation, checksum mismatch handling, shutdown idempotency, and
  incomplete cleanup.
- Swift package tests cover configuration parsing, protocol framing, rejected
  malformed/oversized requests, and lifecycle state transitions without
  requiring a real VM.
- Existing Python and Bun suites remain green.

### Opt-in macOS integration proof

`tests/integration/test_apple_virtualization_integration.py` runs only when
all of the following are true:

```text
ODESSUS_APPLE_VIRTUALIZATION_INTEGRATION=1
ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR=<signed-entitled-helper>
ODESSUS_APPLE_VIRTUALIZATION_KERNEL=<ARM64-Linux-kernel>
ODESSUS_APPLE_VIRTUALIZATION_ROOTFS=<rootfs-with-odessus-guest>
```

Otherwise it skips with a named reason. On a real Apple Silicon macOS host it
runs one harmless fixture command, verifies guest output and exit status,
checks the original checkout hash, inspects the evidence for the Apple
isolation mode and empty network-device list, and verifies VM/helper cleanup.
It never substitutes a host process or fake response for the VM proof.

## Acceptance

- `apple_virtualization_doctor` distinguishes framework capability from a
  signed, asset-ready executor.
- A real ARM64 Linux VM starts locally and runs one harmless argv command over
  AF_VSOCK with no guest network device.
- The Python executor records truthful Apple VM evidence and cleans up its
  per-session rootfs/helper; cleanup failures are visible and incomplete.
- A missing helper, entitlement, kernel, rootfs, or guest agent blocks before
  any host command executes.
- Policy never downgrades a selected Apple VM to Docker or trusted host.
- Unit tests pass on the current Mac without requiring VM assets; the real
  lifecycle is proven only by the opt-in integration test.
