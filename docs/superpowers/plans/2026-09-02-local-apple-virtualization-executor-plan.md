# Local Apple Virtualization.framework Executor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task. Each task ends with an independent verification gate.

**Goal:** Run one harmless argv operation inside a local ARM64 Linux VM backed by Apple Virtualization.framework, with bounded AF_VSOCK transport, truthful evidence, and no remote/cloud or host-process fallback.

**Architecture:** Python remains the policy, readiness, session, workspace, and evidence owner. A signed Swift executable is the only Virtualization.framework owner; it creates one per-session VM, exposes no guest network device, and exchanges bounded host-control frames over stdin/stdout while using a virtio socket to reach a small Linux guest agent. The existing `SessionRunner` registers this executor only when the shared Apple readiness report is fully ready.

**Tech Stack:** Python 3.11+, existing `Executor`/`SessionRunner`/`EvidenceWriter` seams, Swift Package Manager, Swift Foundation + Virtualization.framework, macOS arm64, a dependency-free Linux/arm64 guest agent, AF_VSOCK, virtio-fs, and the existing Bun/OpenTUI adapter.

**Spec:** `docs/superpowers/specs/2026-09-02-local-apple-virtualization-executor.md`

## Global Constraints

- The VM, helper, assets, workspace, and transport remain on the operator's Mac; no provider or third-party cloud VM endpoint is contacted.
- The supported host is Apple Silicon macOS arm64.
- The helper is signed with `com.apple.security.virtualization`.
- The VM has no `VZVirtioNetworkDeviceConfiguration` and no unrestricted or host-default network path.
- The rootfs template is never mounted writable by two sessions; every session receives its own writable copy.
- The selected `apple_virtualization` backend never silently falls back to Docker, trusted host, or a host subprocess.
- Every request, response, output stream, timeout, and shutdown is bounded.
- Prompt text and secret values never enter helper argv or default evidence.
- Unit tests use typed fakes and run without VM assets; real VM tests are opt-in and may skip only with a named prerequisite reason.
- Existing Firecracker code remains untouched by this work.
- Existing Python and Bun conventions remain in place; no new runtime dependency is added for the host protocol or guest agent.

---

### Task 1: Add typed Apple VM configuration and complete readiness checks

**Files:**
- Modify: `server/odessus/apple_virtualization.py`
- Modify: `server/odessus/host_capabilities.py`
- Modify: `tests/unit/test_apple_virtualization.py`
- Modify: `tests/unit/test_host_capabilities.py`

**Interfaces:**
- Produces `AppleVirtualizationConfig` with fields `executor`, `kernel`, `rootfs`, `vcpu_count`, `memory_mib`, and `vsock_port`.
- Produces `load_apple_virtualization_config(env: Mapping[str, str] | None = None) -> tuple[AppleVirtualizationConfig | None, tuple[str, ...]]`.
- Extends `apple_virtualization_doctor()` to validate the helper, entitlement, kernel, and rootfs while keeping framework capability separate from executor availability.
- Keeps `host_backend()` as the only shared platform probe and makes its Darwin branch consume the configured Apple VM paths.

- [ ] **Step 1: Write the failing configuration/readiness tests.**

Add tests with temporary files and injected checks for:

```python
config, issues = load_apple_virtualization_config({
    "ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR": "/tmp/helper",
    "ODESSUS_APPLE_VIRTUALIZATION_KERNEL": "/tmp/vmlinuz",
    "ODESSUS_APPLE_VIRTUALIZATION_ROOTFS": "/tmp/rootfs.ext4",
})
assert config is not None
assert issues == ()
assert config.vcpu_count == 2
assert config.memory_mib == 512
```

Also assert that missing variables, relative paths, zero/negative resource values, and invalid ports return named issues without launching a process. Add a doctor case where macOS arm64 and the framework are present but the helper is unentitled or an asset is missing: `host_capable is True`, `executor_available is False`, and the issue names the missing entitlement/asset.

- [ ] **Step 2: Run the tests and verify the expected failure.**

Run:

```bash
uv run --with pytest python -m pytest \
  tests/unit/test_apple_virtualization.py \
  tests/unit/test_host_capabilities.py -q
```

Expected: collection or assertion failures because the configuration loader and asset checks do not yet exist.

- [ ] **Step 3: Implement the smallest configuration contract.**

Use a frozen dataclass and keep environment names explicit:

```python
@dataclass(frozen=True, slots=True)
class AppleVirtualizationConfig:
    executor: Path
    kernel: Path
    rootfs: Path
    vcpu_count: int = 2
    memory_mib: int = 512
    vsock_port: int = 1024

    def validate(self) -> None:
        for name, path in (
            ("executor", self.executor),
            ("kernel", self.kernel),
            ("rootfs", self.rootfs),
        ):
            if not path.is_absolute():
                raise ValueError(f"{name} must be absolute")
        if self.vcpu_count <= 0 or self.memory_mib <= 0:
            raise ValueError("Apple VM resources must be positive")
        if not 1 <= self.vsock_port <= 65535:
            raise ValueError("vsock_port must be between 1 and 65535")
```

`load_apple_virtualization_config()` must return `(None, issues)` for incomplete or invalid environment input; it must not fabricate defaults for asset paths. Validate file existence in the doctor, not in the loader, so unit tests can distinguish malformed configuration from unavailable assets.

Update `apple_virtualization_doctor()` so framework/architecture checks determine `host_capable`, while helper path, entitlement, kernel, and rootfs checks determine `executor_available`. Preserve the existing injectable callbacks. Update the Darwin branch in `host_capabilities.py` to pass the loaded config when the caller does not provide an explicit report.

- [ ] **Step 4: Run the focused tests.**

Run the command from Step 2. Expected: all configuration, entitlement, asset, and shared-probe tests pass.

- [ ] **Step 5: Commit only this task.**

```bash
git add server/odessus/apple_virtualization.py \
  server/odessus/host_capabilities.py \
  tests/unit/test_apple_virtualization.py \
  tests/unit/test_host_capabilities.py
git commit -m "feat: add Apple VM asset readiness contract"
```

---

### Task 2: Define the bounded host-control protocol and Swift helper package

**Files:**
- Create: `apple-virtualization-helper/Package.swift`
- Create: `apple-virtualization-helper/Sources/OdessusAppleVM/main.swift`
- Create: `apple-virtualization-helper/Sources/OdessusAppleVMCore/ControlProtocol.swift`
- Create: `apple-virtualization-helper/Sources/OdessusAppleVMCore/HelperConfiguration.swift`
- Create: `apple-virtualization-helper/Sources/OdessusAppleVM/VirtualMachineSession.swift`
- Create: `apple-virtualization-helper/Resources/odessus-virtualization.entitlements`
- Create: `apple-virtualization-helper/Tests/OdessusAppleVMTests/ControlProtocolTests.swift`

**Interfaces:**
- The release executable is named `odessus-apple-vm`.
- Its only stdout content is newline-delimited JSON control responses; diagnostics go to stderr.
- Its argv contract is:

```text
odessus-apple-vm \
  --kernel <absolute-file> \
  --rootfs-template <absolute-file> \
  --rootfs-copy <absolute-file> \
  --workspace <absolute-directory> \
  --workspace-mode <ro|rw> \
  --memory-mib <positive-int> \
  --vcpus <positive-int> \
  --vsock-port <1..65535>
```

- The host-control request types are `ready`, `exec`, and `shutdown`.
- An `exec` request contains `version`, `id`, `op`, `argv`, `cwd`, `timeout_ms`, and `max_output_bytes`; `argv` is non-empty and every item is a string.
- An `exec` response contains `version`, `id`, `status`, `exit_code`, `stdout`, `stderr`, and `output_truncated`.
- A `ready` response contains `version`, `id`, `status: "ready"`, and `isolation_mode: "apple_virtualization"`.

- [ ] **Step 1: Write failing protocol tests.**

In Swift tests, assert that valid requests round-trip and that these inputs are rejected before any VM object is created:

```swift
let request = try ControlRequest.decode(#"{"version":1,"id":"r1","op":"exec","argv":["true"],"cwd":"/workspace","timeout_ms":1000,"max_output_bytes":4096}"#)
XCTAssertEqual(request.argv, ["true"])
XCTAssertThrowsError(try ControlRequest.decode(#"{"version":1,"id":"r1","op":"exec","argv":[],"cwd":"/workspace","timeout_ms":1000,"max_output_bytes":4096}"#))
XCTAssertThrowsError(try ControlRequest.decode(String(repeating: "x", count: 65_537)))
```

Add tests for unknown protocol versions, shell-string fields, negative timeouts, output limits over 100_000 bytes, malformed JSON, and duplicate request IDs. Assert that responses never contain a prompt field or environment secret.

- [ ] **Step 2: Run the Swift tests and verify failure.**

On macOS:

```bash
cd apple-virtualization-helper
swift test
```

Expected: failure because the package and protocol types do not yet exist. On a host without Swift, record the toolchain as unavailable and continue unit verification through the Python protocol fixture in Task 4; do not mark the native helper proven.

- [ ] **Step 3: Implement the dependency-free Swift package and protocol.**

Use `Foundation.Codable` with explicit bounds. Reject unknown operations, non-argv execution fields, frames over 64 KiB, and any request that is not terminated by a newline. Keep parser/encoder code independent from Virtualization.framework so it is testable without a VM. Put the protocol and startup configuration in `OdessusAppleVMCore`; keep only VM lifecycle code in the executable target.

Create a macOS executable target with no third-party package dependencies:

```swift
// Package.swift
let package = Package(
    name: "OdessusAppleVM",
    platforms: [.macOS(.v13)],
    products: [.executable(name: "odessus-apple-vm", targets: ["OdessusAppleVM"])],
    targets: [
        .target(name: "OdessusAppleVMCore"),
        .executableTarget(
            name: "OdessusAppleVM",
            dependencies: ["OdessusAppleVMCore"]
        ),
        .testTarget(
            name: "OdessusAppleVMTests",
            dependencies: ["OdessusAppleVMCore"]
        ),
    ]
)
```

`main.swift` must parse argv without a shell, validate files/directories and numeric limits, construct the VM session only after the first valid control request, and return a non-zero exit status for invalid startup configuration. Do not print a banner to stdout.

- [ ] **Step 4: Add the entitlement file and release-build script contract.**

The entitlement file contains only the virtualization entitlement:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>com.apple.security.virtualization</key>
  <true/>
</dict></plist>
```

Add `scripts/build-apple-virtualization-helper.sh` to run `swift build --configuration release`, locate `.build/arm64-apple-macosx/release/odessus-apple-vm`, and sign it with `codesign --force --sign "${CODE_SIGN_IDENTITY:--}" --entitlements apple-virtualization-helper/Resources/odessus-virtualization.entitlements`. The script must fail if `xcrun`, the release binary, or the entitlement file is missing; it must not upload or install anything.

- [ ] **Step 5: Run protocol/package checks.**

```bash
cd apple-virtualization-helper
swift test
swift build --configuration debug
cd ..
sh -n scripts/build-apple-virtualization-helper.sh
```

Expected: protocol tests and package build pass on the supported macOS toolchain. The release binary is not considered executor-ready until the signed entitlement is verified by Task 1's doctor.

- [ ] **Step 6: Commit only this task.**

```bash
git add apple-virtualization-helper scripts/build-apple-virtualization-helper.sh
git commit -m "feat: add Apple VM control helper protocol"
```

---

### Task 3: Add the Linux guest agent and immutable asset contract

**Files:**
- Create: `guest-agent/go.mod`
- Create: `guest-agent/main.go`
- Create: `guest-agent/protocol.go`
- Create: `guest-agent/protocol_test.go`
- Create: `scripts/build-apple-guest-agent.sh`
- Create: `docs/apple-virtualization-assets.md`

**Interfaces:**
- The guest binary is `odessus-guest` for Linux arm64.
- The guest agent listens on AF_VSOCK port `AppleVirtualizationConfig.vsock_port` and accepts only the same version-1 `exec` frame as the Swift helper.
- The build is dependency-free: `guest-agent/go.mod` has no external requirements; the production binary is built with `GOOS=linux GOARCH=arm64 CGO_ENABLED=0`.
- `scripts/build-apple-guest-agent.sh` takes `ODESSUS_GUEST_OUTPUT` or writes `dist/odessus-guest`; it never modifies a rootfs automatically.
- The asset guide documents the required ARM64 kernel, writable rootfs template, and a rootfs provisioning step that installs `/usr/local/bin/odessus-guest` and starts it before readiness.

- [ ] **Step 1: Write failing guest protocol tests.**

Test the portable JSON framing separately from the Linux AF_VSOCK syscall:

```go
func TestRejectsShellStringAndOversizedFrame(t *testing.T) {
    _, err := decodeRequest([]byte(`{"version":1,"op":"exec","command":"echo hi"}`))
    if err == nil { t.Fatal("shell string accepted") }
    _, err = decodeFrame(bytes.Repeat([]byte{'x'}, maxFrameBytes+1))
    if err == nil { t.Fatal("oversized frame accepted") }
}
```

Test argv execution semantics with `argv: ["/bin/true"]`, bounded output, timeout conversion, and a non-zero exit code. The tests must not open a host network socket or invoke a provider CLI.

- [ ] **Step 2: Run the guest tests and verify failure.**

```bash
cd guest-agent
go test ./...
```

Expected: failure because the guest agent package is absent.

- [ ] **Step 3: Implement the bounded agent.**

Use `encoding/json`, `os/exec`, and a Linux AF_VSOCK syscall implementation behind a `//go:build linux` file. The agent must:

- bind only to `VMADDR_CID_ANY` and the configured port;
- read one bounded newline frame at a time;
- reject shell strings, empty argv, unknown fields, invalid working directories, and output/time limits outside the configured ceiling;
- execute `exec.CommandContext` with the decoded argv, never `sh -c`;
- cap stdout/stderr at 100_000 bytes and report truncation; and
- close the connection after each request so a stale session cannot reuse a guest channel.

The portable decoder must be usable by unit tests on macOS, while the AF_VSOCK listener must compile only for Linux. Use no third-party JSON, syscall, or logging packages.

- [ ] **Step 4: Add the build and asset documentation.**

The build script must use:

```bash
: "${ODESSUS_GUEST_OUTPUT:=dist/odessus-guest}"
GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go build -trimpath -o "$ODESSUS_GUEST_OUTPUT" ./guest-agent
```

Fail if `go` is absent or the output is not an executable. The asset guide must state that Odessus does not download kernels/rootfs files, that the rootfs must contain the guest agent, and that a missing asset causes a blocked doctor result.

- [ ] **Step 5: Run guest unit/build checks.**

```bash
cd guest-agent
go test ./...
GOOS=linux GOARCH=arm64 CGO_ENABLED=0 go build -trimpath ./...
cd ..
sh -n scripts/build-apple-guest-agent.sh
```

Expected: portable tests pass and the Linux arm64 build succeeds on a machine with Go. If Go is unavailable, keep the typed source and mark the guest binary build as unverified; the real VM integration must remain skipped.

- [ ] **Step 6: Commit only this task.**

```bash
git add guest-agent scripts/build-apple-guest-agent.sh docs/apple-virtualization-assets.md
git commit -m "feat: add local VM guest agent contract"
```

---

### Task 4: Implement the Python Apple VM executor and fake-helper tests

**Files:**
- Create: `server/odessus/apple_virtualization_executor.py`
- Create: `tests/unit/test_apple_virtualization_executor.py`
- Modify: `server/odessus/evidence.py` only if the existing bounded writer cannot represent the new typed fields

**Interfaces:**
- `AppleVirtualizationExecutor` implements `Executor` and an idempotent `close()`.
- Constructor:

```python
AppleVirtualizationExecutor(
    workspace_root: Path,
    requirements: TaskRequirements,
    config: AppleVirtualizationConfig,
    *,
    session_directory: Path | None = None,
    doctor_fn: Callable[[AppleVirtualizationConfig], AppleVirtualizationReport] = _doctor_for_config,
    process_factory: Callable[..., HelperProcess] = subprocess.Popen,
    startup_timeout_seconds: float = 10.0,
    command_timeout_seconds: float = 30.0,
    max_frame_bytes: int = 64 * 1024,
    max_output_bytes: int = 100_000,
)
```

`_doctor_for_config` is the module-local adapter that invokes the existing
injectable doctor with the config's three paths. `HelperProcess` is a local
`Protocol` covering `stdin`, `stdout`, `stderr`, `poll`, `terminate`, `kill`,
and `wait`.

- `can_run(request: ExecutionRequest) -> CapabilityReport` supports `INSPECT_FILE` and `RUN_COMMAND`, validates the workspace path and task requirements, and performs no process launch.
- `execute(request, evidence=None) -> ExecutionResult` returns `succeeded`, `failed`, or `blocked` using the existing model.
- `close() -> None` is safe to call repeatedly and records `cleanup_status` as `clean` or `incomplete` for the session.
- The fake helper process has typed `stdin`, `stdout`, `stderr`, `poll`, `terminate`, `kill`, and `wait` seams; no test shells out to a host command.

- [ ] **Step 1: Write failing executor tests.**

Cover these independent test cases in
`tests/unit/test_apple_virtualization_executor.py`:

- `test_can_run_never_starts_helper_for_missing_asset`
- `test_execute_sends_argv_and_records_apple_isolation`
- `test_inspect_file_cross_checks_guest_checksum_with_host_checksum`
- `test_guest_checksum_mismatch_fails`
- `test_network_is_never_requested`
- `test_rootfs_template_is_copied_per_session`
- `test_oversized_or_malformed_helper_response_fails`
- `test_command_timeout_stops_helper_and_reports_failed`
- `test_close_is_idempotent_and_records_clean_shutdown`
- `test_shutdown_failure_is_incomplete`

The fake helper response for a successful command must be a real version-1 response, not a precomputed `ExecutionResult`. Assert the exact helper argv includes the configured kernel, rootfs copy, workspace, resource limits, and `--workspace-mode`, and contains no network option. Assert evidence includes:

```json
{
  "isolation_mode": "apple_virtualization",
  "network_devices": [],
  "kernel_sha256": "sha256:…",
  "rootfs_template_sha256": "sha256:…",
  "rootfs_copy_sha256": "sha256:…"
}
```

- [ ] **Step 2: Run the focused tests and verify failure.**

```bash
uv run --with pytest python -m pytest \
  tests/unit/test_apple_virtualization_executor.py -q
```

Expected: collection failure because the executor module and helper types do not yet exist.

- [ ] **Step 3: Implement configuration and capability boundaries.**

Before launching anything, call the doctor seam and return:

```python
CapabilityReport(False, tuple(report.issues))
```

for any unavailable helper, entitlement, kernel, rootfs, platform, or architecture. Reject `RUN_COMMAND` without `shell` or `native_processes`, matching Docker behavior. Resolve all file paths with the existing `resolve_workspace_path()` helper. Keep the input workspace inside the disposable session tree.

- [ ] **Step 4: Implement per-session rootfs and protocol exchange.**

Use a session-local rootfs copy such as `session_directory / "apple-vm-rootfs.ext4"`; copy the configured template with `shutil.copyfile`, hash both files by streaming chunks, and never open the configured template in write mode. Launch the helper with a tuple/list argv and `stdin=PIPE`, `stdout=PIPE`, `stderr=PIPE`, `text=True`.

The Python client must:

1. wait for one bounded `ready` response;
2. send one `exec` frame with the existing `ExecutionRequest.argv`;
3. reject a response with a mismatched ID/version or missing typed fields;
4. write bounded/redacted stdout/stderr through `EvidenceWriter`;
5. use the host checksum for `INSPECT_FILE` and compare it to the guest's first checksum token; and
6. send `shutdown` during `close()`, wait no longer than the configured cleanup timeout, then terminate/kill only the owned helper.

Do not use `shell=True`, `os.system`, SSH, a network socket from Python, or an alternate executor on protocol failure.

- [ ] **Step 5: Implement evidence and cleanup state.**

Record events named `apple_vm_starting`, `apple_vm_ready`, `apple_vm_command_finished`, `apple_vm_failed`, `apple_vm_shutdown`, and `apple_vm_cleanup_failed`. Every event includes the session's Apple isolation mode; none includes prompt text or secret values. If shutdown or rootfs cleanup fails, set the executor's public `cleanup_status` to `incomplete` and return a failed/blocked result rather than reporting a clean success.

- [ ] **Step 6: Run the focused tests and full Python suite.**

```bash
uv run --with pytest python -m pytest \
  tests/unit/test_apple_virtualization_executor.py \
  tests/unit/test_apple_virtualization.py -q
uv run --with pytest python -m pytest tests -q
```

Expected: the new fake-helper tests and the existing suite pass.

- [ ] **Step 7: Commit only this task.**

```bash
git add server/odessus/apple_virtualization_executor.py \
  tests/unit/test_apple_virtualization_executor.py \
  server/odessus/evidence.py
git commit -m "feat: add Apple Virtualization executor"
```

---

### Task 5: Wire readiness, policy routing, CLI, and TUI startup to the executor

**Files:**
- Modify: `server/odessus/cli.py`
- Modify: `server/odessus/session.py`
- Modify: `server/odessus/local_backends.py`
- Modify: `server/odessus/stdio.py`
- Modify: `tui/src/control-plane.ts` only if the overview needs a new typed runtime field
- Modify: `tests/unit/test_cli.py`
- Modify: `tests/unit/test_session.py`
- Modify: `tests/unit/test_local_backends.py`
- Modify: `tests/unit/test_stdio.py`
- Modify: `tui/src/control-plane.test.ts` only if a new response field is added

**Interfaces:**
- `odessus virtualization doctor --json` loads the three `ODESSUS_APPLE_VIRTUALIZATION_*` paths when flags are absent and reports framework/asset/entitlement readiness.
- `odessus backends doctor --json` continues to return both container and host readiness.
- `odessus tui --auto-start-backends` may start OrbStack only after an explicit flag; it never starts a VM at TUI launch. Apple VM readiness is probed only.
- `SessionRunner` receives an `apple_virtualization` executor factory only when the shared doctor says it is available.
- Policy order remains Apple Virtualization → Firecracker for high sensitivity, and Docker → local VM for ordinary Tier 2; no cloud backend key is added.

- [ ] **Step 1: Write failing routing/startup tests.**

Add these named cases to the existing Python test modules:

- `test_high_sensitivity_selects_apple_executor_when_registered`
- `test_missing_apple_executor_blocks_instead_of_downgrading`
- `test_cli_registers_apple_factory_only_when_doctor_is_ready`
- `test_virtualization_doctor_uses_environment_asset_paths`
- `test_tui_startup_probes_apple_backend_without_starting_a_vm`
- `test_stdio_overview_keeps_named_apple_readiness_reason`

Use a fake `AppleVirtualizationReport` and fake executor factory. Assert no `docker`, trusted-host, SSH, or remote backend is selected when the Apple backend is the policy decision but unavailable.

- [ ] **Step 2: Run the tests and verify failure.**

```bash
uv run --with pytest python -m pytest \
  tests/unit/test_cli.py \
  tests/unit/test_session.py \
  tests/unit/test_local_backends.py \
  tests/unit/test_stdio.py -q
```

Expected: failures because the CLI has no Apple executor factory/config wiring.

- [ ] **Step 3: Wire the configured executor into `run_task()`.**

Load the Apple config once in `run_task()`, create an injected doctor report, and add the factory only for a ready report:

```python
apple_config, config_issues = load_apple_virtualization_config()
apple_report = apple_virtualization_doctor(config=apple_config, config_issues=config_issues)
executors = {
    "wasmtime": lambda ws, req: WasmtimeExecutor(ws),
    "docker": lambda ws, req, env=secret_env: DockerExecutor(ws, req, env=env),
}
if apple_report.executor_available and apple_config is not None:
    executors["apple_virtualization"] = (
        lambda ws, req, config=apple_config:
        AppleVirtualizationExecutor(ws, req, config)
    )
```

Use the existing `SessionRunner` available-backend calculation; do not add a second policy implementation. If the selected backend is unavailable, preserve the current `backend_refused_policy_decision`/`executor_capability_refused` evidence path and return blocked.

- [ ] **Step 4: Propagate backend cleanup truthfully through `SessionRunner`.**

Change `_execute_via_backend()` to return a third value, `backend_cleanup_status`, with the literal values `"clean"` and `"incomplete"`. Always call a selected executor's `close()` in a `finally`-equivalent path after launch, including when `execute()` raises. Read the Apple executor's `cleanup_status` after `close()`; convert a close failure to `incomplete` and record `backend_close_failed`.

In `_run_checked()`, combine the backend status with the existing workspace `_cleanup()` result:

```python
workspace_status = self._cleanup(session_directory / "workspace", evidence)
cleanup_status = (
    "clean"
    if backend_cleanup_status == workspace_status == "clean"
    else "incomplete"
)
```

If backend cleanup is incomplete and the execution result is `succeeded`, replace it with the existing blocked cleanup result. Add a regression test proving a successful guest response plus a failed helper shutdown yields `SessionOutcome.cleanup_status == "incomplete"` and never claims clean success. Update only callers/tests affected by the return tuple; do not change the policy decision API.

- [ ] **Step 5: Wire doctor flags/environment and startup reporting.**

Add optional `--executor`, `--kernel`, and `--rootfs` flags to `virtualization doctor`. Explicit flags override environment values. The report must include the helper/asset issues and never launch the helper.

Keep `prepare_local_backends()` responsible only for OrbStack start/probe plus the shared Apple readiness probe. Its `orbstack_started` field must remain false on a normal TUI launch. It must never invoke a Virtualization.framework binary, because VM creation belongs to a selected session executor.

- [ ] **Step 6: Preserve truthful TUI/stdio state.**

Expose the same shared Apple report through the existing `overview` response. If a container-runtime field is added, update the TypeScript union/parser and render it as readiness only; the TUI must not select an executor or grant approval. A missing helper must render `unavailable` with the named reason, not a spinner that never resolves.

- [ ] **Step 7: Verify routing and UI contracts.**

```bash
uv run --with pytest python -m pytest tests -q
cd tui
bun run typecheck
bun test
cd ..
uv run odessus virtualization doctor --json
uv run odessus backends doctor --json
```

Expected: Python and Bun tests pass. On the current machine, the doctor may exit `2` with `Apple Virtualization executor is not installed` and/or Docker unavailable; that is a truthful degraded result, not a test failure in the unit suite. Existing Bun `act(...)` warnings are tracked separately and do not count as VM proof.

- [ ] **Step 8: Commit only this task.**

```bash
git add server/odessus/cli.py server/odessus/session.py \
  server/odessus/local_backends.py server/odessus/stdio.py \
  tests/unit/test_cli.py tests/unit/test_session.py \
  tests/unit/test_local_backends.py tests/unit/test_stdio.py tui/src
git commit -m "feat: route ready Apple VM backend locally"
```

---

### Task 6: Add the opt-in real macOS VM proof and operator workflow

**Files:**
- Create: `tests/integration/test_apple_virtualization_integration.py`
- Create: `scripts/verify-apple-virtualization-helper.sh`
- Modify: `docs/phase-1-operator-guide.md`
- Modify: `README.md`
- Modify: `docs/superpowers/roadmap.md`
- Create: `tests/fixtures/tasks/apple_virtualization_read_only.json` if the existing fixture task cannot express the harmless operation

**Interfaces:**
- Integration is enabled only when `ODESSUS_APPLE_VIRTUALIZATION_INTEGRATION=1` and all three asset environment variables point to local files.
- The verification script checks helper signing/entitlement and invokes only local `codesign`, `swift`, and the Odessus integration test.
- The operator guide documents build, asset configuration, doctor, opt-in integration, and TUI usage without telling operators to launch a separate waiting adapter.

- [ ] **Step 1: Write the opt-in integration test with named skips.**

Use `unittest.skipTest()` or pytest skip markers with explicit messages for:

```text
Apple Virtualization integration is disabled
not macOS arm64
helper path is missing
helper lacks virtualization entitlement
kernel asset is missing
rootfs asset is missing
Swift helper is not runnable
```

The enabled test must create a disposable session root, run one harmless fixture argv such as `("/bin/true",)`, and assert:

```python
outcome.result.status == "succeeded"
outcome.decision.isolation_mode == IsolationMode.APPLE_VIRTUALIZATION
outcome.original_unchanged is True
outcome.cleanup_status == "clean"
```

Inspect `events.jsonl`/`result.json` for `network_devices: []`, the helper/asset hashes, bounded output, and Apple isolation mode. Assert the helper process is gone and the per-session rootfs copy is removed. Never replace a missing prerequisite with a fake success.

- [ ] **Step 2: Run the integration test disabled and verify the named skip.**

```bash
uv run --with pytest python -m pytest \
  tests/integration/test_apple_virtualization_integration.py -q
```

Expected on a normal checkout without configured assets: one named skip and no failure. If the test starts with the integration environment flag, it must fail rather than skip when an explicitly supplied asset is invalid.

- [ ] **Step 3: Add the local verification script and docs.**

The script must use absolute paths and fail closed:

```bash
#!/usr/bin/env bash
set -euo pipefail
: "${ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR:?set helper path}"
codesign -d --entitlements - "$ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR" >/dev/null
uv run --with pytest python -m pytest \
  tests/integration/test_apple_virtualization_integration.py -q
```

Document these commands:

```bash
scripts/build-apple-virtualization-helper.sh
scripts/build-apple-guest-agent.sh
export ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR=/absolute/path/to/odessus-apple-vm
export ODESSUS_APPLE_VIRTUALIZATION_KERNEL=/absolute/path/to/Image
export ODESSUS_APPLE_VIRTUALIZATION_ROOTFS=/absolute/path/to/rootfs.ext4
uv run odessus virtualization doctor --json
ODESSUS_APPLE_VIRTUALIZATION_INTEGRATION=1 \
  scripts/verify-apple-virtualization-helper.sh
```

State clearly that framework readiness without an entitled helper/assets is unavailable, that no cloud fallback exists, and that `odessus tui` probes readiness but does not boot a VM until a policy-selected session is launched.

- [ ] **Step 4: Update the roadmap with evidence.**

If the real proof is not run, keep `Apple Virtualization.framework executor` marked active design/implementation pending and record the exact missing dependency (helper signing, kernel, rootfs, guest agent, or host toolchain). Only mark it complete after the enabled integration command records a real VM lifecycle.

- [ ] **Step 5: Run the final verification matrix.**

```bash
uv run --with pytest python -m pytest tests -q
cd tui
bun run typecheck
bun test
cd ..
uv lock --check
git diff --check
```

On a configured Apple Silicon host, additionally run the enabled integration command and inspect its evidence directory. On an unconfigured host, report the named skip and do not claim the VM lifecycle is proven.

- [ ] **Step 6: Commit only this task.**

```bash
git add tests/integration/test_apple_virtualization_integration.py \
  scripts/verify-apple-virtualization-helper.sh \
  docs/phase-1-operator-guide.md README.md docs/superpowers/roadmap.md \
  tests/fixtures/tasks/apple_virtualization_read_only.json
git commit -m "test: add opt-in local Apple VM lifecycle proof"
```

---

## Final acceptance checklist

- [ ] `apple_virtualization_doctor` reports framework capability separately from signed helper/asset readiness.
- [ ] The Swift helper builds and carries `com.apple.security.virtualization`.
- [ ] The guest agent builds for Linux arm64 and starts before the helper reports ready.
- [ ] A real local ARM64 Linux VM runs one harmless argv command over AF_VSOCK.
- [ ] The VM has no guest network device and evidence records `network_devices: []`.
- [ ] The Python executor never launches a host fallback when Apple VM execution is selected.
- [ ] Rootfs template/copy ownership is per-session and cleanup failures are visible as incomplete.
- [ ] High-sensitivity routing selects Apple VM when ready and blocks when it is unavailable rather than downgrading.
- [ ] Python unit tests and Bun tests pass; the real VM proof is either enabled and passing or explicitly skipped with its prerequisite reason.
- [ ] The plan's deferred boundary remains explicit: no Hyper-V/WSL2 executor, no Firecracker changes, no remote/cloud execution, and no provider authentication work.
