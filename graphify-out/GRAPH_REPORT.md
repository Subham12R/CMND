# Graph Report - .  (2026-09-19)

## Corpus Check
- 121 files · ~74,548 words
- Verdict: corpus is large enough that graph structure adds value.

## Summary
- 1476 nodes · 4745 edges · 67 communities (47 shown, 20 thin omitted)
- Extraction: 71% EXTRACTED · 29% INFERRED · 0% AMBIGUOUS · INFERRED: 1376 edges (avg confidence: 0.51)
- Token cost: 0 input · 0 output

## Community Hubs (Navigation)
- Profiles and Approvals
- Model Validation
- Docker Isolation and Egress
- Apple VM Executor
- Host Backend Selection
- Runtime Probe Types
- Terminal UI Application
- Guest Agent Protocol
- Session Launch Contracts
- Docker Image Management
- Control Plane Services
- Session Lifecycle
- TUI Control Adapter
- Agent Integration Contract
- Egress Proxy Policy
- Bounded Process Output
- Profile Argument Validation
- TUI Dependencies
- Swift Helper Configuration
- Firecracker Executor
- Host Process Supervision
- Host Capability Checks
- Task Request Schema
- Firecracker API Client
- Local Backend Probes
- Apple VM Configuration
- Firecracker Lifecycle
- Swift VM Protocol
- Apple VM Readiness
- Swift Control Errors
- TUI Build Configuration
- Secrets Handling
- Swift Helper Entry
- Guest Agent Commands
- Evidence Recording
- Swift Control Responses
- VM Session Lifecycle
- TUI Adapter Client
- Container Runtime Discovery
- CLI Task Execution
- Swift Session State
- TUI Package Metadata
- CLI and TUI Startup
- Profile Manifest Discovery
- TUI Interaction Tests
- Firecracker Integration Tests
- MCP Configuration
- Process Test Doubles
- Wasmtime Tests
- Swift Package Definition
- Core Product Concepts
- Execution Isolation Concepts
- Apple VM Asset Contract
- Operator Workflow
- Status and Test Strategy
- Guest Agent Build
- Apple Helper Build
- Egress Proxy Build
- Apple VM Verification
- JavaScript Test Fixture
- Server Go Module
- Guest Agent Go Module
- Python Package Module
- Egress Proxy Go Module
- Docker Egress Research

## God Nodes (most connected - your core abstractions)
1. `TaskRequirements` - 122 edges
2. `ExecutionRequest` - 108 edges
3. `EvidenceWriter` - 106 edges
4. `AgentCliProfile` - 90 edges
5. `IsolationMode` - 72 edges
6. `ControlStore` - 68 edges
7. `ExecutionResult` - 66 edges
8. `StdioAdapter` - 61 edges
9. `OperationKind` - 57 edges
10. `DockerExecutor` - 55 edges

## Surprising Connections (you probably didn't know these)
- `AppleVirtualizationExecutorTests` --uses--> `AppleVirtualizationConfig`  [INFERRED]
  tests/unit/test_apple_virtualization_executor.py → server/odessus/apple_virtualization.py
- `FakeProcess` --uses--> `AppleVirtualizationConfig`  [INFERRED]
  tests/unit/test_apple_virtualization_executor.py → server/odessus/apple_virtualization.py
- `CliTests` --uses--> `AppleVirtualizationConfig`  [INFERRED]
  tests/unit/test_cli.py → server/odessus/apple_virtualization.py
- `DecideCommandTests` --uses--> `AppleVirtualizationConfig`  [INFERRED]
  tests/unit/test_cli.py → server/odessus/apple_virtualization.py
- `DockerDoctorCliTests` --uses--> `AppleVirtualizationConfig`  [INFERRED]
  tests/unit/test_cli.py → server/odessus/apple_virtualization.py

## Import Cycles
- None detected.

## Hyperedges (group relationships)
- **Local Execution Backend Family** — docs_research_2026_09_02_local_sandbox_backends_firecracker, docs_research_2026_09_02_local_sandbox_backends_apple_virtualization, docs_research_2026_09_02_local_sandbox_backends_hyperv [EXTRACTED 1.00]
- **Phase 1 Operator Platform** — context_control_plane, superpowers_specs_2026_08_27_trusted_host_control_plane_mvp_trusted_host_control_plane, superpowers_phase_2026_08_27_phase_1_trusted_host_tui_mvp_phase_1_mvp [INFERRED 0.95]

## Communities (67 total, 20 thin omitted)

### Community 0 - "Profiles and Approvals"
Cohesion: 0.05
Nodes (60): Connect, ApprovalGrantResult, ApprovalRequestListResult, ApprovalRequestResult, _Connection, ControlStore, ControlStoreHealth, ControlStoreSchema (+52 more)

### Community 1 - "Model Validation"
Cohesion: 0.05
Nodes (42): BackendKind, ExecutionTier, Executor, datetime, Protocol, RepositoryProfile, Sensitivity, TaskRequirements (+34 more)

### Community 2 - "Docker Isolation and Egress"
Cohesion: 0.06
Nodes (22): DockerExecutor, CommandRunner, Path, Tier-2a backend with offline or enforced allowlisted networking. The task…, Remove task/gateway/network; idempotent and visibly fail-closed., EgressAllowlist, EgressAllowlistError, EgressDestination (+14 more)

### Community 3 - "Apple VM Executor"
Cohesion: 0.06
Nodes (22): AppleVirtualizationExecutor, AppleVirtualizationProtocolError, HelperProcess, _mount_mode(), Path, Protocol, ValueError, Stop the owned helper/VM and remove the session rootfs copy. (+14 more)

### Community 4 - "Host Backend Selection"
Cohesion: 0.09
Nodes (11): HostBackendReport, The best local backend candidate for the current host., _count_mcp_servers(), ManagedSession, Path, Small, versioned JSON-lines boundary for local operator adapters., Configured MCP servers per agent CLI, from local config files only. Odessus…, Count configured MCP servers in one agent config file. Returns (count, issue);… (+3 more)

### Community 5 - "Runtime Probe Types"
Cohesion: 0.12
Nodes (21): IO, ContainerRuntimeKind, ContainerRuntimeReport, StrEnum, DockerExecutorError, RuntimeError, A Docker lifecycle operation could not be completed safely., CapabilityReport (+13 more)

### Community 6 - "Terminal UI Application"
Cohesion: 0.08
Nodes (38): activeSessionCount(), AgentsSidebar(), App(), AppProps, COLORS, ControlPlaneState, filterPaletteEntries(), formatTokenCount() (+30 more)

### Community 7 - "Guest Agent Protocol"
Cohesion: 0.09
Nodes (31): Buffer, Closer, fitResponse(), Context, handleGuestConnection(), newBoundedScanner(), parseGuestPort(), parseUint() (+23 more)

### Community 8 - "Session Launch Contracts"
Cohesion: 0.12
Nodes (19): ControlPlaneUnavailable, LaunchRequest, LaunchSessionResult, RuntimeError, AgentCliProfileResult, ManagedSessionListResult, OutputPage, PolicyDecision (+11 more)

### Community 9 - "Docker Image Management"
Cohesion: 0.12
Nodes (18): ImageRunner, DockerImage, DockerImageError, DockerImageRegistry, _has_tag(), parse_docker_image(), ValueError, The requested image is invalid or not materialized locally. (+10 more)

### Community 10 - "Control Plane Services"
Cohesion: 0.12
Nodes (11): ControlPlane, Path, Operator-owned seam for profiles and trusted-host session lifecycle., Return the shared local backend readiness report., ManagedSessionResult, OutputCursor, Byte offsets for independently captured stdout and stderr streams., ControlPlaneTests (+3 more)

### Community 11 - "Session Lifecycle"
Cohesion: 0.11
Nodes (10): _ProcessSupervisor, ManagedSession, ManagedSessionState, Protocol, UUID, Cancel all in-process sessions before the control plane exits., _RunningProcess, _RuntimeSession (+2 more)

### Community 12 - "TUI Control Adapter"
Cohesion: 0.13
Nodes (32): AdapterMethod, AdapterResult, controlPlaneStateFromResponse(), DiscoveredProfile, hostBackendFromValue(), HostBackendMode, isHostBackendMode(), isInteger() (+24 more)

### Community 13 - "Agent Integration Contract"
Cohesion: 0.06
Nodes (33): Agent Integration Contract, Deterministic Policy Engine, Disposable Workspace, Replayable Evidence, Apple Virtualization.framework, Firecracker on Linux KVM, Hyper-V Backend, Local-only Backend Research (+25 more)

### Community 14 - "Egress Proxy Policy"
Cohesion: 0.15
Nodes (25): Conn, egressPolicy, closeConnection(), copyConnection(), dialAllowed(), Context, isPublicDestination(), main() (+17 more)

### Community 15 - "Bounded Process Output"
Cohesion: 0.12
Nodes (7): BinaryIO, Popen, _BoundedOutput, Path, One argv-only child process group owned by a supervisor., RunningHostProcess, Signals

### Community 16 - "Profile Argument Validation"
Cohesion: 0.14
Nodes (10): CompletedProcess, AgentCliProfile, An operator-selected local agent CLI; never contains credentials., DiscoveredExecutable, profile_id_for_executable(), ProfileService, Path, UUID (+2 more)

### Community 17 - "TUI Dependencies"
Cohesion: 0.07
Nodes (27): @opentui/core, @opentui/react, opentui-spinner, react, dependencies, @opentui/core, @opentui/react, opentui-spinner (+19 more)

### Community 18 - "Swift Helper Configuration"
Cohesion: 0.11
Nodes (19): HelperConfiguration, HelperConfigurationError, duplicateOption, .errorDescription, invalidPath, invalidValue, missingPath, missingValue (+11 more)

### Community 19 - "Firecracker Executor"
Cohesion: 0.16
Nodes (10): FirecrackerExecutor, FirecrackerLaunchError, FirecrackerLaunchResult, FirecrackerProcess, Path, Protocol, RuntimeError, MicrovmDoctorReport (+2 more)

### Community 20 - "Host Process Supervision"
Cohesion: 0.13
Nodes (10): HostProcessOutput, HostProcessSupervisor, A bounded incremental snapshot of the child process output., Runs argv-only host children in owned process groups with hard bounds., Path, Explicitly non-isolated adapter for one connected local agent CLI., TrustedHostExecutor, HostProcessSupervisorTests (+2 more)

### Community 21 - "Host Capability Checks"
Cohesion: 0.17
Nodes (16): PathCheck, _candidate_for(), _config_from_env(), _darwin_report(), _exists(), host_backend(), _hyperv_issues(), _linux_report() (+8 more)

### Community 22 - "Task Request Schema"
Cohesion: 0.14
Nodes (22): Any, ArgumentParser, Static, dependency-free task-request schema for agent integrations. Agent CLIs…, build_parser(), _decision_document(), _dumps(), _exit_code_for_status(), _host_backend_document() (+14 more)

### Community 23 - "Firecracker API Client"
Cohesion: 0.16
Nodes (8): FirecrackerApiClient, FirecrackerApiError, FirecrackerResponse, Path, RuntimeError, socket, FakeUnixSocket, FirecrackerApiClientTests

### Community 24 - "Local Backend Probes"
Cohesion: 0.14
Nodes (12): HostProbe, RuntimeProbe, run_tui(), LocalBackendStartupReport, _orbstack_running(), prepare_local_backends(), CommandRunner, Readiness and bounded startup results for local execution backends. (+4 more)

### Community 25 - "Apple VM Configuration"
Cohesion: 0.17
Nodes (6): AppleVirtualizationConfig, AppleVirtualizationReport, _doctor_for_config(), FakeStdin, FakeStream, AppleVirtualizationCliTests

### Community 26 - "Firecracker Lifecycle"
Cohesion: 0.17
Nodes (13): Boot probe: start a configured Firecracker microVM and shut it down. Never…, run_microvm_boot(), run_microvm_doctor(), doctor(), doctor_host(), FirecrackerConfig, Path, Answer "can this machine ever host Firecracker?" without asset paths. (+5 more)

### Community 27 - "Swift VM Protocol"
Cohesion: 0.13
Nodes (17): String, VirtualMachineSessionError, alreadyStarted, .errorDescription, guestNotReady, invalidGuestResponse, missingSocketDevice, notStarted (+9 more)

### Community 28 - "Apple VM Readiness"
Cohesion: 0.15
Nodes (8): apple_virtualization_doctor(), _has_virtualization_entitlement(), load_apple_virtualization_config(), Path, Report host capability separately from an installed VM executor., _readable(), Odessus: policy-driven local repository execution harness., AppleVirtualizationDoctorTests

### Community 29 - "Swift Control Errors"
Cohesion: 0.16
Nodes (11): ControlProtocolError, duplicateRequestID, .errorDescription, frameTooLarge, invalidJSON, invalidObject, invalidRequest, unexpectedField (+3 more)

### Community 30 - "TUI Build Configuration"
Cohesion: 0.11
Nodes (17): bun, DOM, ESNext, src/**/*.ts, src/**/*.tsx, compilerOptions, jsx, jsxImportSource (+9 more)

### Community 31 - "Secrets Handling"
Cohesion: 0.25
Nodes (10): default_secrets_path(), load_secrets(), Path, ValueError, The local secret store cannot be used safely., Load KEY=VALUE pairs from the local store. The store is user-owned and must be…, SecretsError, LoadSecretsTests (+2 more)

### Community 32 - "Swift Helper Entry"
Cohesion: 0.17
Nodes (9): readControlLine(), runHelper(), String, writeResponse(), RequestTracker, Foundation, OdessusAppleVMCore, Set (+1 more)

### Community 33 - "Guest Agent Commands"
Cohesion: 0.12
Nodes (17): CodingKeys, argv, cwd, error, exitCode, id, isolationMode, maxOutputBytes (+9 more)

### Community 34 - "Evidence Recording"
Cohesion: 0.21
Nodes (5): EvidenceWriter, Path, Bounded text capture (stdout/stderr), scrubbed like all evidence., EvidenceWriterTests, RedactionTests

### Community 35 - "Swift Control Responses"
Cohesion: 0.23
Nodes (10): ControlResponse, Operation, exec, ready, shutdown, Bool, Int, String (+2 more)

### Community 36 - "VM Session Lifecycle"
Cohesion: 0.25
Nodes (6): VirtualMachineSession, ControlRequest, NSObject, VZVirtioSocketConnection, VZVirtualMachine, VZVirtualMachineDelegate

### Community 37 - "TUI Adapter Client"
Cohesion: 0.25
Nodes (9): AdapterClient, cancelSession(), launchSession(), loadSessionsState(), loadStats(), readSessionOutput(), runProfileAction(), client (+1 more)

### Community 38 - "Container Runtime Discovery"
Cohesion: 0.23
Nodes (6): _probe(), CommandRunner, Resolve a Docker-compatible runtime without mutating global context. A running…, resolve_container_runtime(), ContainerRuntimeTests, _Runner

### Community 39 - "CLI Task Execution"
Cohesion: 0.23
Nodes (9): _docker_options(), Agent entry point: one JSON object on stdout, fixed exit codes. Odessus…, run_task(), load_task(), Path, ValueError, Agent-facing validation failure; message must stay structured., TaskValidationError (+1 more)

### Community 40 - "Swift Session State"
Cohesion: 0.36
Nodes (8): ResultBox, Void, waitForResult(), Darwin, Error, Result, Value, Virtualization

### Community 41 - "TUI Package Metadata"
Cohesion: 0.18
Nodes (10): sharp, dependencies, sharp, devDependencies, vitest, name, scripts, test (+2 more)

### Community 43 - "Profile Manifest Discovery"
Cohesion: 0.36
Nodes (4): package_manifest_signals(), profile_repository(), Path, RepositoryProfileTests

### Community 44 - "TUI Interaction Tests"
Cohesion: 0.36
Nodes (5): frame(), openPalette(), press(), readyPlane, typeIntoPalette()

### Community 46 - "MCP Configuration"
Cohesion: 0.40
Nodes (4): npx, chrome-devtools, context7, github

## Knowledge Gaps
- **130 isolated node(s):** `github`, `npx`, `context7`, `PackageDescription`, `Darwin` (+125 more)
  These have ≤1 connection - possible missing edges or undocumented components.
- **20 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `TaskRequirements` connect `Model Validation` to `Profiles and Approvals`, `Docker Isolation and Egress`, `Apple VM Executor`, `Evidence Recording`, `Runtime Probe Types`, `Host Backend Selection`, `CLI Task Execution`, `Session Launch Contracts`, `Docker Image Management`, `Control Plane Services`, `Session Lifecycle`, `Profile Argument Validation`, `Apple VM Configuration`?**
  _High betweenness centrality (0.061) - this node is a cross-community bridge._
- **Why does `EvidenceWriter` connect `Evidence Recording` to `Profiles and Approvals`, `Model Validation`, `Docker Isolation and Egress`, `Apple VM Executor`, `Runtime Probe Types`, `Session Launch Contracts`, `Control Plane Services`, `Session Lifecycle`, `Firecracker Integration Tests`, `Process Test Doubles`, `Profile Argument Validation`, `Firecracker Executor`, `Host Process Supervision`, `Task Request Schema`, `Apple VM Configuration`, `Firecracker Lifecycle`?**
  _High betweenness centrality (0.059) - this node is a cross-community bridge._
- **Why does `StdioAdapter` connect `Host Backend Selection` to `Profiles and Approvals`, `Model Validation`, `Docker Isolation and Egress`, `Session Launch Contracts`, `Control Plane Services`, `Profile Argument Validation`?**
  _High betweenness centrality (0.039) - this node is a cross-community bridge._
- **Are the 53 inferred relationships involving `TaskRequirements` (e.g. with `AppleVirtualizationExecutor` and `AppleVirtualizationProtocolError`) actually correct?**
  _`TaskRequirements` has 53 INFERRED edges - model-reasoned connections that need verification._
- **Are the 40 inferred relationships involving `ExecutionRequest` (e.g. with `AppleVirtualizationExecutor` and `AppleVirtualizationProtocolError`) actually correct?**
  _`ExecutionRequest` has 40 INFERRED edges - model-reasoned connections that need verification._
- **Are the 67 inferred relationships involving `EvidenceWriter` (e.g. with `AppleVirtualizationExecutor` and `AppleVirtualizationProtocolError`) actually correct?**
  _`EvidenceWriter` has 67 INFERRED edges - model-reasoned connections that need verification._
- **Are the 52 inferred relationships involving `AgentCliProfile` (e.g. with `ControlPlane` and `ControlPlaneUnavailable`) actually correct?**
  _`AgentCliProfile` has 52 INFERRED edges - model-reasoned connections that need verification._