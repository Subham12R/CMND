# Odessus

Odessus is a local-first execution and supervision plane for coding-agent CLIs (`claude`, `codex`, `gemini`, `opencode`, `pi`, `agy`, or custom binaries). Its control plane separates deterministic policy, isolated execution backends, hash-chained evidence, and Merkle session memory from the agent CLIs proposing code changes. "Local-first" describes where policy enforcement, orchestration, and audit storage run, **not** a promise that a third-party cloud coding CLI keeps prompts on-device.

---

## Table of contents

- [Overview](#overview)
- [Features](#features)
- [System architecture](#system-architecture)
- [Feature flows](#feature-flows)
- [Data & storage](#data--storage)
- [Execution backends](#execution-backends)
- [Project layout](#project-layout)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [CLI & Stdio RPC overview](#cli--stdio-rpc-overview)
- [Development & testing](#development--testing)
- [macOS build & bundle](#macos-build--bundle)
- [Roadmap vs current build](#roadmap-vs-current-build)
- [Known limitations](#known-limitations)
- [Documentation index](#documentation-index)
- [License](#license)

---

## Overview

Odessus is organized as a strict multi-tier supervision workspace:

| Tier | Stack | Role |
| --- | --- | --- |
| **Native macOS app** | Swift 6 + SwiftUI + SwiftTerm (`apps/macos/`) | Apple-aesthetic multi-session desktop workspace, floating prompt composer, Herdr-style auto-layout terminals, Light/Dark/Auto mode, Merkle Inspector |
| **Terminal operator shell** | Bun + TypeScript + React (`apps/tui/`) | OpenTUI command-palette interface (`odessus tui`) for profiles, launches, approvals, and live output |
| **Control plane server** | Python >= 3.11 (`server/odessus/`) | Authoritative policy engine, pipeline `stage_lock` fencing, disposable workspaces, Merkle memory, executors, version-1 stdio JSON-RPC adapter |
| **Isolation runtimes** | Go + Swift (`runtimes/`) | Signed `Virtualization.framework` helper, Linux arm64 guest agent, static HTTP/CONNECT egress proxy, proof Docker image |
| **Control store** | PostgreSQL 17 + `pgvector` (Unix socket) | Durable session registry, agent profiles, expiring capability approvals, extension SHA-256 manifests |

Design goal: **operator surfaces hold zero policy.** Neither the SwiftUI macOS app nor the OpenTUI shell imports agent SDKs, stores provider credentials, or authorizes host access; both communicate strictly over bounded version-1 JSON-lines stdio (`odessus tui-adapter`), and an unavailable backend blocks instead of silently downgrading.

---

## Features

### Implemented

- **Cross-CLI supervision & custom binaries** — Discover, probe (`--version`), explicitly connect, and register known coding-agent CLIs (`claude`, `codex`, `gemini`, `opencode`, `pi`, `agy`) or unlisted local executables via tokenized `launch_args`; Odessus never stores provider credentials inside profiles.
- **Consecutive multi-harness pipelines (`StageSpec`)** — Run multiple harnesses sequentially inside one singular `session_id` under per-session single-writer `stage_lock` fencing so consecutive agents never overlap or corrupt workspace state.
- **Unified Merkle session memory (`.odessus/session_memory.json`)** — Incremental SHA-256 Merkle DAG tracks changed files across stages using `(st_mtime_ns, st_size)` subtree pruning and a bounded LRU chunk store (`8,192` entries / `32 MiB`); each subsequent stage picks up work directly from `.odessus/session_memory.json` with zero prompt dumping.
- **Error provenance & safe rollback** — Failed stages pin non-zero exit codes directly to culprit file paths and line-bounded Merkle chunk digests (`ErrorRecord`, `odessus tree trace-error`) and support targeted or full `odessus tree rollback` while preserving secrets and `.odessus/`.
- **Prompt-aware policy engine & custom presets** — Deterministic classifier (`classify_prompt_requirements()`) categorizes prompts into `WorkKind` modes (`read_only`, `workspace_edit`, `network_sync`, `execution`, `full_trusted`), synthesizes provider/package egress allowlists, and applies `ExecutionPreset` (`auto_route`, `safe_read_only`, `workspace_edit`, `network_sync`, `full_trusted`, `custom`) and harness focusing.
- **Truthful isolation tiers & Docker Sandboxes (`sbx`) selection** — Labels every session accurately as `wasmtime`, `docker`, `docker_sandbox` (`direct_mount` or `clone`), `apple_virtualization`, or `trusted_host`. Unauthenticated `sbx` reports `sbx login` remediation alongside explicit operator-consented container fallback.
- **Docker container allowlisted egress** — Runs containers on an internal Docker network routed solely through a static Go CONNECT proxy (`runtimes/egress-proxy`) permitting only explicit `host:port` destinations, with secret values injected via `~/.odessus/secrets.env` and redacted from logs/evidence.
- **Hash-chained tamper-evident evidence** — Every session writes `decision.json`, `git_context.json`, `changes.json`, `events.jsonl` (SHA-256 chained), `result.json`, and terminal/stage records; verified offline with `odessus evidence verify <session>`.
- **Apple-aesthetic macOS app (`apps/macos/`)** — Antigravity-style sidebar (back/forward nav, search, pinned conversations, project threads), floating composer with `+` Custom Needs popover (presets, `sbx` mode, custom hosts, pipeline builder), Herdr-style responsive `PaneGridDimensions` with per-pane close + `harnessSessionId` replay preservation, Inspector `Merkle` tab, and Light/Dark/Auto theme toggle synced across SwiftUI, `WindowChrome`, and SwiftTerm.

### Not included / Deferred / Retired

- **Firecracker (`firecracker_executor.py`)** is retired from routing and runtime selection (legacy files remain for historical tests).
- **Windows Hyper-V / WSL2 execution** is paused.
- **Cloud-hosted accounts, shared keys, and remote VM orchestration** do not exist in Odessus.
- **Enforceable mid-turn third-party CLI tool interposition** (brokered tool calls) and **global extension promotion** remain deferred (see [`docs/reference/roadmap.md`](docs/reference/roadmap.md)).

---

## System architecture

```text
┌──────────────────────────────────────────────────────────────────────────┐
│                 Operator Surfaces (Zero Policy Logic)                    │
│   Native macOS SwiftUI App (apps/macos)  │  OpenTUI Shell (apps/tui)     │
│   - Antigravity sidebar & Composer       │  - Command palette & panes    │
│   - Herdr PaneGrid + Light/Dark/Auto     │  - Keyboard workflows         │
└────────────────────────────────────┬─────────────────────────────────────┘
                                     │ Version-1 JSON-lines stdio
                                     ▼
┌──────────────────────────────────────────────────────────────────────────┐
│               Python Control Plane (server/odessus/)                     │
│                                                                          │
│  ┌───────────────┐   ┌──────────────┐   ┌─────────────────────────────┐  │
│  │   stdio.py    │──▶│  policy.py   │──▶│      control_plane.py       │  │
│  │  RPC router   │   │  & router.py │   │ stage_lock · PTY/subprocess │  │
│  └───────────────┘   └──────────────┘   └──────────────┬──────────────┘  │
│                                                        │                 │
│     ┌──────────────────────┬───────────────────────────┼──────────────┐  │
│     ▼                      ▼                           ▼              ▼  │
│  merkle.py +         control_store.py            evidence.py      executors
│  session_memory.py   (PostgreSQL 17 +           (hash-chained     - wasmtime
│  (.odessus/*.json)    pgvector Unix socket)      events.jsonl)    - docker + proxy
│                                                                   - docker_sandbox
│                                                                   - apple_vm + vsock
│                                                                   - trusted_host
└──────────────────────────────────────────────────────────────────────────┘
```

### Consecutive multi-harness pipeline & Merkle handoff

```mermaid
sequenceDiagram
    participant UI as macOS App / CLI
    participant CP as control_plane.py
    participant Mem as session_memory.json + Merkle
    participant S0 as Stage 0 (Harness A)
    participant S1 as Stage 1 (Harness B)
    participant Ev as evidence.py

    UI->>CP: session_launch_pipeline(stages=[A, B], objective, custom_needs)
    CP->>Mem: snapshot baseline MerkleTree & save initial session_memory.json
    CP->>S0: acquire stage_lock, start Harness A (PTY or headless)
    S0-->>CP: exit (code 0 or non-zero)
    CP->>Mem: incremental update(), trace_error() if non-zero, write .odessus/session_memory.json
    CP->>Ev: append hash-chained merkle_checkpoint + update panes.json
    CP->>S1: acquire stage_lock, launch Harness B in same copied workspace
    S1->>Mem: read .odessus/session_memory.json (diff + error provenance) directly
    S1-->>CP: exit 0 (clear_error() on fix)
    CP->>Ev: finalize result.json, changes.json, verify source_hash unchanged
```

### Layer responsibilities

| Layer | File(s) | Responsibility |
| --- | --- | --- |
| **Wire boundary & CLI** | `server/odessus/stdio.py`, `cli.py` | Bounded JSON-lines RPC handlers (`tui-adapter`), strict schema validation, subcommand dispatch |
| **Policy & advisory routing** | `policy.py`, `router.py`, `egress_policy.py` | Prompt classification (`WorkKind`), preset enforcement, host/port allowlist parsing, advisory local LLM routing |
| **Orchestration & workspaces** | `control_plane.py`, `workspace.py`, `pty_process.py`, `host_process.py` | Disposable repository copies (excluding secrets & `.odessus`), `stage_lock` fencing, PTY/subprocess ownership |
| **Merkle memory & evidence** | `merkle.py`, `session_memory.py`, `evidence.py`, `git_context.py` | Subtree SHA-256 hashing, chunk cache, culprit tracing, rollback, hash-chained `events.jsonl` verification |
| **Executors** | `wasmtime_executor.py`, `docker_executor.py`, `docker_sandbox_executor.py`, `apple_virtualization_executor.py`, `trusted_host_executor.py` | Boundary-specific command & agent execution |
| **Native helpers & UI** | `apps/macos/`, `apps/tui/`, `runtimes/*` | macOS SwiftUI client, Bun terminal UI, Swift Apple VM helper, Go guest agent & egress proxy |

---

## Feature flows

### 1. Consecutive multi-harness pipelines & unified memory
Launching a multi-stage pipeline creates one singular `session_id` and one disposable copy of the target repository. A per-session `stage_lock` serializes stages so only one harness writes to the workspace at a time. At every stage transition, `MerkleTree.update()` computes `(st_mtime_ns, st_size)` deltas and updates `<workspace>/.odessus/session_memory.json` with `stage_history`, `cumulative_diff`, current `merkle_root`, and each stage's `harness_session_id`.

### 2. Prompt-aware policy & custom mode presets
`classify_prompt_requirements()` inspects prompts semantically to determine `WorkKind` (`read_only`, `workspace_edit`, `network_sync`, `execution`, `full_trusted`), infers required ecosystem registries (e.g., `pypi.org:443`, `registry.npmjs.org:443`) or known provider hosts (`AGENT_PROVIDER_HOSTS`), and combines them with operator `ExecutionPreset` / `CustomPolicyNeeds` settings (`focus_profile_id`, `focus_harness_name`, custom `allow_hosts`). Preview decisions interactively before running via `policy_evaluate`.

### 3. Docker container allowlisted egress & `sbx` sandboxes
Container executions (`docker`) use an internal Docker network with no direct internet route; outbound traffic goes strictly through the static Linux arm64 Go CONNECT proxy (`dist/odessus-egress-proxy`), which rejects wildcard rules, URL schemes, and private/link-local/loopback resolved IPs. MicroVM launches (`docker_sandbox`) expose `DockerSandboxMode` (`direct_mount` vs `clone`), label sandboxes with `odessus.session` and `odessus.harness` for leak-free cleanup, diagnose `sbx login` failures honestly, and offer explicit fallback to `docker` when selected.

### 4. Error provenance, safe rollback & tamper-evident logs
When any stage exits non-zero, `_checkpoint_stage()` records an `ErrorRecord` containing failing file paths and line-bounded Merkle chunk SHA-256 digests (`trace_error()`), clearing automatically once a downstream stage succeeds. Operators can inspect failures with `odessus tree trace-error`, restore clean state with `odessus tree rollback` (which preserves `.env` / secret files and excluded directories), and validate log integrity via `odessus evidence verify <session-dir>`.

### 5. Native macOS app (`apps/macos/`)
The SwiftUI macOS app provides an Antigravity-style navigation sidebar (back/forward stack, live conversation search, pinned conversations, collapsible project threads), a floating prompt composer with a `+` Custom Needs popover and ordered pipeline builder, Herdr-style auto-tiling `PaneGridDimensions` (`3` panes tile `[2, 1]` with full-width bottom cell) where closing any pane (`xmark`) smoothly reflows open terminals while preserving `harnessSessionId` and clickable transcript replay in the Stage History Strip, an Inspector `Merkle` tab showing the stage hash chain and error provenance, and a Light/Dark/Auto appearance switcher synchronized across SwiftUI, `WindowChrome`, and SwiftTerm.

---

## Data & storage

Odessus keeps operational state locally on the host:

| Store / Path | Contents & Rules |
| --- | --- |
| `~/.odessus/postgres-socket` | PostgreSQL 17 + `pgvector` Unix domain socket (TCP disabled; never exposed on a network port) |
| `~/.odessus/secrets.env` | Operator API/OAuth keys (`chmod 600`), injected only for named `--secret` keys in isolated runs; redacted as `[REDACTED]` in logs/evidence |
| `<workspace>/.odessus/session_memory.json` | Live unified session memory for consecutive harnesses inside a disposable workspace (excluded from Merkle & git diffs) |
| `<evidence_dir>/` | `decision.json`, `git_context.json`, `changes.json`, `source_changes.json`, `panes.json`, `session_memory.json`, `terminal-*.txt`, `stdout.txt`, `stderr.txt`, `events.jsonl` (hash-chained), `result.json` |

---

## Execution backends

| Backend Label | Mechanism | Network Egress | Secret Injection | Status |
| --- | --- | --- | --- | --- |
| `wasmtime` | Embedded Wasmtime WASM sandbox | Disabled | None | Implemented (bounded analysis) |
| `docker` | Hardened OCI container (`--cap-drop ALL`, read-only rootfs, internal network) | Exact `host:port` allowlist via `egress-proxy` | Named keys from `secrets.env` | Implemented & proven (`docs/proof/`) |
| `docker_sandbox` | Docker Sandboxes (`sbx`) microVM (`direct_mount` or `clone`) | Verified global `sbx` deny-by-default policy | Named keys when configured | Implemented; opt-in; requires `sbx login` |
| `apple_virtualization` | macOS `Virtualization.framework` ARM64 Linux VM (`AF_VSOCK` + `virtio-fs`) | No guest NIC | None | Implemented; opt-in local VM assets |
| `trusted_host` | Copied repository workspace on macOS host (`env` allowlisted) | Inherits host user | Not injected; uses host auth | Implemented; explicit per-run confirmation |
| `firecracker` | Linux KVM microVM | — | — | Retired (code retained, unrouted) |

---

## Project layout

```text
Odessus/
├── apps/
│   ├── macos/               # Swift 6 SwiftUI + SwiftTerm native desktop app (`OdessusKit`, `OdessusApp`, `OdessusProbe`)
│   └── tui/                 # Bun + React OpenTUI operator shell (`odessus tui`)
├── server/odessus/          # Authoritative Python control plane, policy, Merkle DAG, executors, CLI & stdio RPC
├── runtimes/
│   ├── apple-vm/            # Signed Virtualization.framework Swift helper (`odessus-apple-vm`)
│   ├── guest-agent/         # Static Linux arm64 Go guest command server (`odessus-guest`)
│   ├── egress-proxy/        # Static Linux arm64 Go HTTP/CONNECT allowlisted proxy (`odessus-egress-proxy`)
│   └── docker/              # Container image definitions (e.g. `claude-agent/`)
├── scripts/                 # macOS bundle, egress proxy, Apple VM asset builders, and Docker proof script
├── tests/                   # Offline Python unit tests (`tests/unit/`), integration proofs (`tests/integration/`), fixtures
├── docs/                    # Unified documentation (`guides/`, `reference/`, `research/`, `proof/`, `superpowers/`)
├── FOLDER_STRUCTURE.md      # Detailed file-by-file structural guide
├── TEST.md                  # Multi-language test commands, coverage map, and safety invariants
└── LICENSE                  # Proprietary license (All Rights Reserved — not open source)
```

For a module-by-module map, see [`FOLDER_STRUCTURE.md`](FOLDER_STRUCTURE.md).

---

## Quick start

### Prerequisites

- macOS on Apple Silicon (primary host target; PostgreSQL 17 + `pgvector` for control store)
- **Python >= 3.11** with [`uv`](https://docs.astral.sh/uv/)
- **Xcode / Swift 6** (for `apps/macos/` and `runtimes/apple-vm/`)
- **Go** (for `runtimes/egress-proxy/` and `runtimes/guest-agent/`)
- **Bun** (for `apps/tui/`)
- **OrbStack** (preferred Docker runtime on macOS) or compatible Docker daemon

### 1. Install dependencies & verify environment

```bash
uv sync
uv run odessus doctor
```

Start local PostgreSQL 17 (Unix socket only at `~/.odessus/postgres-socket`):

```bash
brew services start postgresql@17
```

Verify Docker readiness (never alters your global Docker context):

```bash
uv run odessus docker doctor --json
```

### 2. Run a Wasmtime probe (no Docker required)

```bash
uv run odessus wasm probe \
  --repository tests/fixtures/demo_repo \
  --task tests/fixtures/tasks/read_only.json \
  --json
```

### 3. Run an isolated Docker agent session

```bash
docker --context orbstack pull ubuntu:24.04
uv run odessus docker pin --image ubuntu:24.04 --json
./scripts/build-docker-egress-proxy.sh

export ODESSUS_DOCKER_IMAGE='ubuntu@sha256:<digest-from-docker-pin>'
export ODESSUS_DOCKER_ALLOW_HOSTS='api.example.com:443'
export ODESSUS_DOCKER_EGRESS_PROXY_BINARY="$PWD/dist/odessus-egress-proxy"
```

### 4. Run a trusted-host agent CLI or launch the UI

```bash
# Discover locally installed coding CLIs
uv run odessus agent discover --json

# Launch one supervised trusted-host CLI run (copied workspace + hash-chained evidence)
uv run odessus agent run \
  --agent codex \
  --repository "$PWD" \
  --prompt "Summarize pending items." \
  --confirm-trusted-host

# Or build and open the native macOS desktop app
./scripts/build-odessus-app.sh
open dist/Odessus.app

# Or start the OpenTUI terminal interface
uv run odessus tui
```

---

## Configuration

| Variable | Purpose |
| --- | --- |
| `ODESSUS_REPO` / `ODESSUS_TUI_ADAPTER` | Explicit checkout path or `odessus` binary override for `apps/macos/` |
| `ODESSUS_REPOSITORY` | Initial repository path passed to `odessus tui` |
| `ODESSUS_MAX_SESSIONS` | Maximum concurrent active supervised sessions (default `4`) |
| `ODESSUS_SECRETS_FILE` | Path to `chmod 600` secrets env file (default `~/.odessus/secrets.env`) |
| `ODESSUS_TRUSTED_HOST_ENV_ALLOW` | Comma-separated extra env variable names forwarded to trusted-host children |
| `ODESSUS_DOCKER_IMAGE` | Digest-pinned image reference (`name@sha256:...`) for isolated Docker runs |
| `ODESSUS_DOCKER_ALLOW_HOSTS` | Explicit `host:port` egress allowlist (empty by default) |
| `ODESSUS_DOCKER_EGRESS_PROXY_BINARY` | Path to static `odessus-egress-proxy` binary (default `dist/odessus-egress-proxy`) |
| `ODESSUS_DOCKER_TIMEOUT_SECONDS` / `ODESSUS_DOCKER_MEMORY_MB` | Timeout and memory ceiling for Docker sessions |
| `ODESSUS_DOCKER_SANDBOX` | Opt-in (`1`) enablement flag for Docker Sandboxes (`sbx`) CLI checks |
| `ODESSUS_ROUTER_BASE_URL` / `ODESSUS_ROUTER_MODEL` | Local LM Studio router endpoint and active routing model |
| `ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR` / `KERNEL` / `ROOTFS` | Absolute local asset paths for `apple_virtualization` VM execution |

---

## CLI & Stdio RPC overview

### Core `odessus` CLI commands

| Command | Purpose |
| --- | --- |
| `odessus doctor` | Consolidated dependency check across Python store, Docker, proxy, `sbx`, and Apple VM |
| `odessus agent discover` / `agent run` | Discover connected CLIs; execute a CLI (`--sbx-mode`, `--harness`, `--confirm-trusted-host`) |
| `odessus run` / `decide` / `schema task` | Validate task schema, inspect deterministic policy decision, run isolated command |
| `odessus tree trace-error` / `rollback` | Pin errors to Merkle chunks or roll back workspace files safely |
| `odessus evidence verify <dir>` | Verify `events.jsonl` hash chain and SHA-256 digests for all recorded artifacts |
| `odessus docker doctor` / `pin` | Inspect OrbStack/Docker daemon status and pin local image digests |
| `odessus sandbox doctor` / `virtualization doctor` | Inspect Docker Sandboxes (`sbx`) or Apple Virtualization helper readiness |
| `odessus tui` / `tui-adapter` | Launch OpenTUI frontend or run version-1 stdio JSON-RPC adapter |

### Key version-1 stdio JSON-RPC methods (`server/odessus/stdio.py`)

- **Control & health:** `ping`, `health`, `overview`, `stats`, `container_runtime`, `runtime_start`, `isolation_options`
- **Profiles & approvals:** `profiles`, `profile_probe`, `profile_connect`, `profile_custom`, `approvals`, `approval_decide`, `extensions`, `extension_register`, `route`, `router_models`, `policy_evaluate`
- **Sessions, pipelines & memory:** `sessions`, `session_launch`, `session_launch_pipeline`, `session_cancel`, `session_evidence`, `read_session_output`, `session_memory`
- **Multi-pane interactive PTY:** `session_add_agent`, `session_close_agent`, `session_stage_close`, `session_panes`, `terminal_read`, `terminal_write`, `terminal_resize`

---

## Development & testing

All tests use offline fakes in `tests/unit/` and opt-in real-runtime checks in `tests/integration/`. See [`TEST.md`](TEST.md) for the complete matrix and security invariants.

```bash
# Python control plane suite
uv run --with pytest python -m pytest tests -q

# Native macOS app & protocol client tests
cd apps/macos && swift test

# OpenTUI shell typecheck & tests
cd apps/tui && bun run typecheck && bun test

# Native runtime helpers (Swift Apple VM + Go proxy & guest agent)
cd runtimes/apple-vm && swift test
(cd runtimes/egress-proxy && go test ./...) && (cd runtimes/guest-agent && go test ./...)
```

---

## macOS build & bundle

`scripts/build-odessus-app.sh` compiles `apps/macos/` in release configuration, creates `dist/Odessus.app`, bakes `OdessusRepositoryPath` into `Info.plist`, and ad-hoc signs the bundle (`codesign --verify --strict`):

```bash
./scripts/build-odessus-app.sh
open dist/Odessus.app
```

Ad-hoc signing verifies bundle integrity locally without a Developer ID notarization certificate. Override the control-plane path at runtime via `ODESSUS_REPO` or `ODESSUS_TUI_ADAPTER`.

---

## Roadmap vs current build

- **Implemented today:** deterministic & prompt-aware policy engine, `ExecutionPreset` / `CustomPolicyNeeds`, incremental Merkle tree + `.odessus/session_memory.json`, consecutive multi-stage pipeline orchestration with `stage_lock`, `odessus tree trace-error` / `rollback`, Docker allowlisted egress with static Go proxy, `sbx` `direct_mount`/`clone` + fallback diagnostics, hash-chained `evidence verify`, OpenTUI (`apps/tui/`), and native macOS SwiftUI app (`apps/macos/`).
- **Environment-gated proofs:** full real-daemon `sbx` execution (`sbx login` + strict global policy) and opt-in `Apple Virtualization.framework` VM lifecycle (`scripts/build-apple-assets.sh --integration`).
- **Deferred / Retired:** brokered mid-execution tool interposition, global extension promotion, lightweight SQLite fallback store, Windows Hyper-V/WSL2 execution (paused), and Firecracker routing (retired). See [`docs/reference/roadmap.md`](docs/reference/roadmap.md).

---

## Known limitations

- **Trusted-host mode is not sandboxing:** even inside a copied workspace, an agent launched with `trusted_host` inherits your macOS user permissions, keychain, and default network.
- **Third-party CLI approvals are cooperative:** Odessus enforces launch policy, workspace isolation, and egress proxies at runtime boundaries, whereas mid-turn tool choices inside closed-source agent binaries depend on that CLI's own tool loop.
- **Control store requires local PostgreSQL Unix socket:** `apps/macos/` and `apps/tui/` report `Control store unavailable` until PostgreSQL 17 with `pgvector` is running on `~/.odessus/postgres-socket`.
- **Single-host concurrency ceiling:** active supervised sessions default to `ODESSUS_MAX_SESSIONS=4`.

---

## Documentation index

| Document | Audience | Contents |
| --- | --- | --- |
| [`FOLDER_STRUCTURE.md`](FOLDER_STRUCTURE.md) | Contributors | Full directory layout across `apps/`, `server/`, `runtimes/`, `scripts/`, `tests/`, `docs/` |
| [`TEST.md`](TEST.md) | Contributors | Security invariants, multi-language test commands, coverage tables, integration proofs |
| [`docs/README.md`](docs/README.md) | All | Unified documentation hub |
| [`docs/guides/operator-guide.md`](docs/guides/operator-guide.md) | Operators | Setup, running UI surfaces, troubleshooting fail-closed states |
| [`docs/guides/agent-contract.md`](docs/guides/agent-contract.md) | CLI integrators | `schema task`, `run`, exit codes, secret injection, boundaries |
| [`docs/guides/apple-vm-assets.md`](docs/guides/apple-vm-assets.md) | macOS VM users | Building signed helper, guest agent, kernel, and rootfs assets |
| [`docs/reference/glossary.md`](docs/reference/glossary.md) | All | Definitions for isolation labels, Merkle memory, and pipelines |
| [`docs/reference/roadmap.md`](docs/reference/roadmap.md) | Product / contributors | Delivered milestones, deferred items, hardware decisions |
| [`docs/research/multi-cli-supervision-report.md`](docs/research/multi-cli-supervision-report.md) | Research | Supervision architecture report & proposed router formalization |
| [`docs/research/submission-summary.md`](docs/research/submission-summary.md) | Research | Deliverables overview & competitor prior-art mapping |
| [`docs/superpowers/`](docs/superpowers/) | Contributors | Historical specs, implementation plans, phase contracts, pickup log |

---

## License

**Proprietary — All Rights Reserved (not open source).**

Copyright (c) 2026 Subham Karmakar. No license or right to use, copy, modify, or distribute this software is granted without explicit written permission from the copyright holder. See [`LICENSE`](LICENSE).
