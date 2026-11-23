# Testing Odessus (`TEST.md`)

Odessus treats tests as proof boundaries, not smoke checklists. Because Odessus supervises coding-agent CLIs across trust boundaries, the test suites explicitly separate **fast deterministic unit verification** from **environment-gated real-runtime proofs**, and verify that failures fail closed rather than silently downgrading isolation.

---

## Table of Contents

- [Testing Philosophy & Security Invariants](#testing-philosophy--security-invariants)
- [Multi-Language Test Matrix](#multi-language-test-matrix)
- [Test Directory Organization (`tests/`)](#test-directory-organization-tests)
- [Subsystem Test Coverage](#subsystem-test-coverage)
- [Environment-Gated Integration Proofs](#environment-gated-integration-proofs)
- [Contributor Rules](#contributor-rules)

---

## Testing Philosophy & Security Invariants

Every test tier upholds five core invariants:

1. **Zero fabricated isolation:** Unit tests use fakes and never claim container or hypervisor isolation without a real runtime proof. Unavailable backends must return `blocked` / `unavailable`, never silently fall back to `trusted_host`.
2. **Offline determinism in `tests/unit/`:** Unit tests require no Docker daemon, PostgreSQL server, hardware KVM, Firecracker rootfs, or cloud LLM credentials.
3. **Secret protection:** Tests verify secret-named files (`.env`, `.pem`, private keys) never copy into session workspaces, never enter Merkle chunk caches, never appear in environment variables unless explicitly allowlisted, and are redacted before JSON/text serialization.
4. **Evidence integrity & fail-closed checks:** Tests mutate, truncate, and reorder `events.jsonl` and session artifacts to prove `odessus evidence verify` catches any tampering.
5. **Single-writer & path safety:** Tests exercise consecutive stage `stage_lock` fencing, traversal-safe `MerkleTree.rollback()`, and safe ID sanitization in `session_memory.py`.

---

## Multi-Language Test Matrix

| Component | Stack | Command | Current Observed Scope |
| --- | --- | --- | --- |
| **Control Plane (Unit)** | Python (`pytest`) | `uv run --with pytest python -m pytest tests/unit -q` | Fast deterministic behavioral & contract suites (37 files) |
| **Control Plane (Full)** | Python (`pytest`) | `uv run --with pytest python -m pytest tests -q` | Unit suite + opt-in integration tests (skips gracefully when assets/daemons absent) |
| **Native macOS App & Protocol Kit** | Swift 6 (`swift test`) | `cd apps/macos && swift test` | `OdessusKitTests` (`64` tests across actions, layout, streaming, terminal filter, models) |
| **OpenTUI Terminal Shell** | TypeScript + Bun | `cd apps/tui && bun run typecheck && bun test` | TypeScript check + `37` tests across UI state & stdio adapter contracts |
| **Apple Virtualization Helper** | Swift (`swift test`) | `cd runtimes/apple-vm && swift test` | `OdessusAppleVMTests` (`9` tests for control protocol & helper config) |
| **Docker Egress Proxy** | Go (`go test`) | `cd runtimes/egress-proxy && go test -v ./...` | `5` test groups verifying strict `host:port` allowlists & private-IP SSRF blocking |
| **Linux Guest Agent** | Go (`go test`) | `cd runtimes/guest-agent && go test -v ./...` | `4` tests covering `argv`-only execution, bounded output, exit codes, and timeouts |
| **macOS Release App Bundle** | Swift Release + `codesign` | `./scripts/build-odessus-app.sh` | Builds `dist/Odessus.app` and runs `codesign --verify --strict` |
| **Shell Scripts** | Bash (`bash -n`) | `bash -n scripts/*.sh` | Syntax check across all build & proof scripts |

---

## Test Directory Organization (`tests/`)

### `tests/unit/`
Fast, deterministic unit tests. They mock or substitute external runtimes (`subprocess`, Docker CLI, `sbx`, PTY timing, PostgreSQL socket, local router models) and must execute reliably in offline environments.

### `tests/integration/`
Environment-gated proofs that require real host runtimes or local VM assets (`Docker`/`OrbStack`, `Apple Virtualization.framework` signed helper + ARM64 kernel/rootfs, or Linux `/dev/kvm`). When prerequisites are missing, tests **must skip with an explicit reason** rather than mocking a real isolation result:
- `tests/integration/test_docker_integration.py` — gated by `ODESSUS_DOCKER_INTEGRATION=1`
- `tests/integration/test_apple_virtualization_integration.py` — gated by `ODESSUS_APPLE_VIRTUALIZATION_INTEGRATION=1`
- `tests/integration/test_firecracker_integration.py` — gated by KVM/Firecracker assets (retired area)

### `tests/fixtures/`
Harmless input fixtures shared across unit and integration runs (`demo_repo/`, `tasks/read_only.json`, `tasks/agent_cli.json`, `tasks/native_test.json`, `tasks/unknown_key.json`). Fixtures are strictly passive test inputs, never executable production code.

---

## Subsystem Test Coverage

### Python Control Plane (`tests/unit/`)

| Area | Test File(s) | What Is Verified |
| --- | --- | --- |
| **Merkle DAG & Unified Memory** | `test_merkle.py`, `test_session_memory.py` | Incremental `(st_mtime_ns, st_size)` updates, LRU chunk cache eviction, secret-chunk exclusion, `ErrorRecord` provenance tracing, traversal-safe `rollback()`, `.odessus/session_memory.json` serialization |
| **Policy & Prompt Routing** | `test_policy.py`, `test_router.py`, `test_egress_policy.py`, `test_models.py`, `test_tasks.py` | `WorkKind` prompt classification, `ExecutionPreset` evaluation, custom allowlisted hosts, harness focusing, pipeline recommendations |
| **Consecutive Pipeline & RPCs** | `test_control_plane.py`, `test_stdio.py`, `test_cli.py`, `test_host_process.py`, `test_pty_process.py` | Single-writer `stage_lock`, consecutive stage handoff, `close_stage` advancement, original-repo tripwire, PTY streaming, version-1 stdio JSON-RPC validation, `odessus tree trace-error` / `rollback` |
| **Isolation Backends** | `test_docker_executor.py`, `test_docker_sandbox_executor.py`, `test_container_runtime.py`, `test_apple_virtualization.py`, `test_apple_virtualization_executor.py`, `test_apple_asset_script.py`, `test_wasmtime.py`, `test_wasmtime_executor.py`, `test_trusted_host_executor.py`, `test_local_backends.py`, `test_host_capabilities.py`, `test_images.py` | OrbStack context selection, static proxy internal networking, `sbx` `direct_mount` vs `clone` & `sbx login` diagnostics, Apple VM asset normalization, Wasmtime sandboxing, trusted-host env allowlisting |
| **Evidence, Security & State** | `test_evidence.py`, `test_evidence_integrity.py`, `test_secrets.py`, `test_workspace.py`, `test_git_context.py`, `test_session.py`, `test_control_store.py`, `test_extensions.py`, `test_profile.py`, `test_profiles.py` | Hash-chained `events.jsonl` verification, artifact SHA-256 pinning, secret redaction, secret file exclusion from copied workspaces, git/PR stack resolution |
| **Legacy Retained Tests** | `test_firecracker_api.py`, `test_firecracker_executor.py`, `test_microvm.py` | Retained contract tests for legacy retired Firecracker modules |

### Native macOS Client (`apps/macos/Tests/OdessusKitTests/`)

| Test Suite | Purpose |
| --- | --- |
| `ActionTests.swift` | Typed `session_launch`, `approval_decide`, `session_cancel`, `session_launch_pipeline`, `session_memory`, `session_stage_close`, `policy_evaluate`, and `isolation_options` (`sbx` fallback & modes) wire tests |
| `AdapterClientTests.swift` | JSON-RPC framing, out-of-order response matching, size caps, timeouts, clean disconnects |
| `TerminalLayoutTests.swift` | Responsive Herdr grid calculations (`PaneGridDimensions.calculate`, `rowCounts` bottom expansion) |
| `AgentStreamTests.swift`, `OutputTests.swift` | Incremental agent JSON-lines stream parsing & bounded output buffering |
| `TerminalFilterTests.swift` | Escape-sequence filtering (stripping `modifyOtherKeys` across chunk boundaries) |
| `ModelTests.swift`, `LaunchResolverTests.swift`, `SessionStepsTests.swift` | Adapter discovery path resolution, state step derivation, and model decoding |

---

## Environment-Gated Integration Proofs

Run these explicitly on machines with the required runtimes configured:

```bash
# 1. Real Docker allowlisted-egress proof (requires OrbStack + pinned image + egress proxy binary)
scripts/build-docker-egress-proxy.sh
docker --context orbstack pull ubuntu:24.04
export ODESSUS_DOCKER_IMAGE="$(uv run odessus docker pin --image ubuntu:24.04 --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["image"])')"
export ODESSUS_DOCKER_ALLOW_HOSTS='example.com:443'
export ODESSUS_DOCKER_EGRESS_PROXY_BINARY="$PWD/dist/odessus-egress-proxy"
ODESSUS_DOCKER_INTEGRATION=1 uv run --with pytest python -m pytest tests/integration/test_docker_integration.py -q

# 2. Full real Claude Code proof inside an isolated Docker container
./scripts/prove-docker-agent.sh

# 3. Real Apple Virtualization.framework Linux ARM64 VM lifecycle proof
scripts/build-apple-assets.sh --auto-start-orbstack --force --integration
```

---

## Contributor Rules

1. Add new unit tests under `tests/unit/` unless a test requires a real hypervisor, daemon, or OS VM framework to prove an isolation claim.
2. Any change touching workspace copying, secrets, or evidence serialization **must** keep `tests/unit/test_evidence_integrity.py` and `tests/unit/test_secrets.py` green without relaxing redaction assertions.
3. Any change to version-1 stdio RPCs in `server/odessus/stdio.py` must update both `tests/unit/test_stdio.py` and the corresponding Swift/TypeScript contract tests in `apps/macos/Tests/OdessusKitTests/` and `apps/tui/src/control-plane.test.ts`.
4. Never commit `.odessus/`, `dist/`, `.pytest_cache/`, or `.build/` test/build artifacts.
