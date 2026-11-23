<div align="center">

# CMND

### Command center for all your harnesses.

A local-first execution and supervision plane for coding-agent CLIs (`claude`, `codex`, `gemini`, `opencode`, `pi`, `agy`, or custom binaries) — with deterministic policy, isolated runtimes, hash-chained evidence, and unified Merkle session memory.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Swift 6](https://img.shields.io/badge/Swift-6.0-F05138?logo=swift&logoColor=white)](apps/macos/Package.swift)
[![macOS 14+](https://img.shields.io/badge/macOS-14%2B-000000?logo=apple&logoColor=white)](apps/macos/)
[![TypeScript / Bun](https://img.shields.io/badge/Bun-1.4%2B-f9f1e1?logo=bun&logoColor=black)](apps/tui/package.json)
[![Go 1.22+](https://img.shields.io/badge/Go-1.22%2B-00ADD8?logo=go&logoColor=white)](runtimes/egress-proxy/go.mod)

[Quick Start](#quick-start) · [Features](#features) · [Architecture](#architecture) · [Documentation](docs/README.md) · [Contributing](CONTRIBUTING.md)

</div>

---

## Why CMND?

Running multiple coding-agent CLIs against real repositories usually means juggling disconnected terminal tabs, opaque permissions, lost context between tools, and zero audit trail.

**CMND** separates **policy, isolation, memory, and evidence** from the agent CLIs proposing code changes:

- **Operator surfaces hold zero policy.** Neither the native macOS app (`apps/macos/`) nor the OpenTUI shell (`apps/tui/`) imports agent SDKs, stores provider credentials, or authorizes host access. Both speak strictly over version-1 JSON-lines stdio (`cmnd tui-adapter`).
- **Fail-closed isolation.** Unavailable backends block with clear diagnostics instead of silently downgrading to host execution.
- **Local-first control plane.** Policy enforcement, orchestration, Merkle memory, and audit storage run locally on your machine *(note: third-party cloud coding CLIs still send prompts to their own configured providers when allowed)*.

---

## Features

- **Cross-CLI supervision & custom binaries** — Discover, probe (`--version`), connect, and run coding-agent CLIs (`claude`, `codex`, `gemini`, `opencode`, `pi`, `agy`) or any custom local executable without storing provider credentials in CMND profiles.
- **Consecutive multi-harness pipelines (`StageSpec`)** — Chain multiple harnesses sequentially inside one `session_id` under single-writer `stage_lock` fencing so agents never stomp on each other's edits.
- **Unified Merkle session memory (`.cmnd/session_memory.json`)** — Incremental SHA-256 Merkle DAG with `(st_mtime_ns, st_size)` subtree pruning and a bounded LRU chunk cache lets downstream harnesses pick up state directly without prompt dumping.
- **Error provenance & safe rollback** — Failed stages pin non-zero exit codes to culprit files and line-bounded Merkle chunk digests (`cmnd tree trace-error`) and support targeted or full `cmnd tree rollback` while preserving secrets and `.cmnd/`.
- **Prompt-aware policy & presets** — Deterministic classifier (`classify_prompt_requirements()`) maps prompts to `WorkKind` modes, synthesizes package/provider egress allowlists, and supports `ExecutionPreset` (`auto_route`, `safe_read_only`, `workspace_edit`, `network_sync`, `full_trusted`, `custom`).
- **Truthful isolation tiers** — Accurately labels every run as `wasmtime`, `docker` (with static Go `host:port` CONNECT egress proxy), `docker_sandbox` (`sbx` `direct_mount` or `clone`), `apple_virtualization` (`Virtualization.framework` ARM64 Linux VM), or `trusted_host`.
- **Hash-chained tamper-evident evidence** — Every session writes `decision.json`, `git_context.json`, `changes.json`, SHA-256 hash-chained `events.jsonl`, `result.json`, and transcripts; verify offline with `cmnd evidence verify <session>`.
- **Native macOS app & OpenTUI shell** — Swift 6 / SwiftUI desktop workspace (`apps/macos/`) with Herder-style auto-tiling terminals, floating prompt composer, Merkle Inspector, and Light/Dark/Auto mode; plus a keyboard-first OpenTUI terminal UI (`apps/tui/`).

---

## Quick Start

### Prerequisites

- **macOS 14+ (Apple Silicon)** *(primary target)*
- **Python >= 3.11** with [`uv`](https://docs.astral.sh/uv/)
- **PostgreSQL 17 + `pgvector`** *(for the local control store at `~/.cmnd/postgres-socket`)*
- **Xcode / Swift 6** *(for `apps/macos/` and `runtimes/apple-vm/`)*
- **Bun 1.4+** *(for `apps/tui/`)* & **Go 1.22+** *(for `runtimes/egress-proxy/` and `runtimes/guest-agent/`)*
- **OrbStack** or Docker *(optional, for isolated container / `sbx` runs)*

### 1. Clone & install

```bash
git clone https://github.com/Subham12R/CMND.git
cd CMND
uv sync
uv run cmnd doctor
```

Start local PostgreSQL 17 (Unix socket only; TCP disabled):

```bash
brew services start postgresql@17
```

### 2. Run a quick Wasmtime probe (no Docker required)

```bash
uv run cmnd wasm probe \
  --repository tests/fixtures/demo_repo \
  --task tests/fixtures/tasks/read_only.json \
  --json
```

### 3. Discover & supervise a coding-agent CLI

```bash
# Discover locally installed coding CLIs
uv run cmnd agent discover --json

# Run one supervised trusted-host session (copied workspace + hash-chained evidence)
uv run cmnd agent run \
  --agent codex \
  --repository "$PWD" \
  --prompt "Summarize pending items." \
  --confirm-trusted-host
```

### 4. Launch the Native macOS App or OpenTUI

```bash
# Build and open the native macOS SwiftUI app (ad-hoc signed)
./scripts/build-cmnd-app.sh
open dist/CMND.app

# Or launch the OpenTUI terminal interface
uv run cmnd tui
```

<details>
<summary><strong>Isolated Docker execution with allowlisted egress</strong></summary>

```bash
docker --context orbstack pull ubuntu:24.04
uv run cmnd docker pin --image ubuntu:24.04 --json
./scripts/build-docker-egress-proxy.sh

export CMND_DOCKER_IMAGE='ubuntu@sha256:<digest-from-docker-pin>'
export CMND_DOCKER_ALLOW_HOSTS='api.example.com:443'
export CMND_DOCKER_EGRESS_PROXY_BINARY="$PWD/dist/cmnd-egress-proxy"
```

</details>

---

## Architecture

```text
┌──────────────────────────────────────────────────────────────────────────┐
│                 Operator Surfaces (Zero Policy Logic)                    │
│   Native macOS SwiftUI App (apps/macos)  │  OpenTUI Shell (apps/tui)     │
│   - Sidebar, Composer & Merkle Inspector │  - Command palette & panes    │
│   - Herder PaneGrid + Light/Dark/Auto    │  - Keyboard workflows         │
└────────────────────────────────────┬─────────────────────────────────────┘
                                     │ Version-1 JSON-lines stdio
                                     ▼
┌──────────────────────────────────────────────────────────────────────────┐
│               Python Control Plane (server/cmnd/)                        │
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
│  (.cmnd/*.json)       pgvector Unix socket)      events.jsonl)    - docker + proxy
│                                                                   - docker_sandbox
│                                                                   - apple_vm + vsock
│                                                                   - trusted_host
└──────────────────────────────────────────────────────────────────────────┘
```

### Execution Backends

| Backend | Mechanism | Network Egress | Secret Injection | Status |
| --- | --- | --- | --- | --- |
| `wasmtime` | Embedded Wasmtime WASM sandbox | Disabled | None | Implemented |
| `docker` | Hardened OCI container (`--cap-drop ALL`, RO rootfs, internal net) | Exact `host:port` allowlist via `egress-proxy` | Named keys (`~/.cmnd/secrets.env`) | Implemented & proven |
| `docker_sandbox` | Docker Sandboxes (`sbx`) microVM (`direct_mount` / `clone`) | Verified global `sbx` deny-by-default policy | Named keys when configured | Opt-in (`sbx login`) |
| `apple_virtualization` | macOS `Virtualization.framework` ARM64 Linux VM (`AF_VSOCK`) | No guest NIC | None | Opt-in local VM assets |
| `trusted_host` | Copied repository workspace on host (allowlisted env) | Inherits host user | Uses host auth | Explicit confirmation |

---

## Project Layout

```text
CMND/
├── apps/
│   ├── macos/               # Swift 6 SwiftUI + SwiftTerm native app (CMNDKit, CMNDApp, CMNDProbe)
│   └── tui/                 # Bun + React OpenTUI operator shell (cmnd tui)
├── server/cmnd/             # Python control plane, policy, Merkle DAG, executors, CLI & stdio RPC
├── runtimes/
│   ├── apple-vm/            # Signed Virtualization.framework Swift helper (cmnd-apple-vm)
│   ├── guest-agent/         # Static Linux arm64 Go guest command server (cmnd-guest)
│   ├── egress-proxy/        # Static Linux arm64 Go HTTP/CONNECT allowlisted proxy (cmnd-egress-proxy)
│   └── docker/              # Container image definitions
├── scripts/                 # macOS app bundle, egress proxy, Apple VM & Docker proof scripts
├── tests/                   # Offline Python unit tests (tests/unit/), integration proofs, fixtures
├── docs/                    # Guides, architecture reference, research & design specs
├── CONTRIBUTING.md          # Contribution workflow & security invariants
├── SECURITY.md              # Vulnerability disclosure & threat boundaries
├── TEST.md                  # Multi-language test matrix & safety invariants
└── LICENSE                  # MIT License
```

See [`FOLDER_STRUCTURE.md`](FOLDER_STRUCTURE.md) for a module-by-module guide.

---

## Testing

All unit tests run offline using explicit fakes; environment-gated integration proofs live in `tests/integration/`. See [`TEST.md`](TEST.md) for details.

```bash
# Python control plane
uv run --with pytest python -m pytest tests/unit -q

# Native macOS app & protocol client (Swift 6)
cd apps/macos && swift test

# OpenTUI shell (TypeScript + Bun)
cd apps/tui && bun run typecheck && bun test

# Native runtimes (Swift Apple VM + Go proxy & guest agent)
cd runtimes/apple-vm && swift test
(cd runtimes/egress-proxy && go test ./...) && (cd runtimes/guest-agent && go test ./...)
```

---

## Configuration

| Variable | Purpose |
| --- | --- |
| `CMND_REPO` / `CMND_TUI_ADAPTER` | Explicit checkout path or `cmnd` binary override for `apps/macos/` |
| `CMND_REPOSITORY` | Initial repository path passed to `cmnd tui` |
| `CMND_MAX_SESSIONS` | Maximum concurrent supervised sessions (default `4`) |
| `CMND_SECRETS_FILE` | Path to `chmod 600` secrets env file (default `~/.cmnd/secrets.env`) |
| `CMND_DOCKER_IMAGE` | Digest-pinned image reference (`name@sha256:...`) for Docker runs |
| `CMND_DOCKER_ALLOW_HOSTS` | Explicit `host:port` egress allowlist (empty by default) |
| `CMND_DOCKER_EGRESS_PROXY_BINARY` | Path to static `cmnd-egress-proxy` binary (default `dist/cmnd-egress-proxy`) |
| `CMND_DOCKER_SANDBOX` | Opt-in (`1`) enablement flag for Docker Sandboxes (`sbx`) |
| `CMND_ROUTER_BASE_URL` / `CMND_ROUTER_MODEL` | Local LM Studio router endpoint and active model |
| `CMND_APPLE_VIRTUALIZATION_EXECUTOR` / `KERNEL` / `ROOTFS` | Absolute local asset paths for `apple_virtualization` |

---

## Documentation

| Document | Contents |
| --- | --- |
| [`docs/README.md`](docs/README.md) | Unified documentation hub |
| [`docs/guides/operator-guide.md`](docs/guides/operator-guide.md) | Setup, UI surfaces, troubleshooting fail-closed states |
| [`docs/guides/agent-contract.md`](docs/guides/agent-contract.md) | `schema task`, `run`, exit codes, secret injection |
| [`docs/guides/apple-vm-assets.md`](docs/guides/apple-vm-assets.md) | Building Apple Virtualization helper, guest agent, kernel & rootfs |
| [`docs/reference/glossary.md`](docs/reference/glossary.md) | Definitions for isolation tiers, Merkle memory, and pipelines |
| [`docs/reference/roadmap.md`](docs/reference/roadmap.md) | Delivered milestones, deferred items, and future direction |
| [`FOLDER_STRUCTURE.md`](FOLDER_STRUCTURE.md) | Detailed file-by-file structural guide |
| [`TEST.md`](TEST.md) | Multi-language test commands and security invariants |

---

## Contributing & Community

Contributions are welcome! Please read:

- [`CONTRIBUTING.md`](CONTRIBUTING.md) — development setup, coding standards, security invariants, and PR workflow
- [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) — community standards
- [`SECURITY.md`](SECURITY.md) — private vulnerability reporting and security scope
- [`CHANGELOG.md`](CHANGELOG.md) — release history

---

## License

CMND is open-source software licensed under the [MIT License](LICENSE).

Copyright (c) 2026 Subham Karmakar.
