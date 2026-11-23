# CMND Repository & Folder Structure (`FOLDER_STRUCTURE.md`)

Complete directory layout and architectural map of the CMND workspace.

---

## Top-Level Layout

```text
CMND/
├── README.md                  # System overview, architecture flows, quick start, and reference index
├── FOLDER_STRUCTURE.md        # This repository structure guide
├── TEST.md                    # Multi-language testing matrix, invariants, and integration proofs
├── LICENSE                    # MIT License (open source)
├── CONTRIBUTING.md            # Contribution guidelines & security invariants
├── CODE_OF_CONDUCT.md         # Contributor Covenant v2.1
├── SECURITY.md                # Vulnerability reporting & security boundaries
├── CHANGELOG.md               # Release history
├── .github/                   # GitHub issue forms & pull request template
├── pyproject.toml             # Python package metadata, dependencies, `cmnd` CLI entry point, pytest config
├── uv.lock                    # Locked Python dependency versions
├── .mcp.json                  # Local MCP tooling configuration
│
├── apps/                      # Operator user interfaces (zero policy logic; talk via stdio JSON-RPC)
│   ├── macos/                 # Native SwiftUI macOS application (Swift 6 + SwiftTerm)
│   └── tui/                   # OpenTUI terminal application (Bun + TypeScript + React)
│
├── server/                    # Authoritative Python control plane & execution engines
│   └── cmnd/               # Production Python package (`cmnd`)
│
├── runtimes/                  # Isolated guest/helper/proxy binaries & container definitions
│   ├── apple-vm/              # Entitled macOS Virtualization.framework Swift helper (`cmnd-apple-vm`)
│   ├── guest-agent/           # Dependency-free Linux arm64 AF_VSOCK guest command server (`cmnd-guest`)
│   ├── egress-proxy/          # Static Go HTTP/CONNECT allowlisted-egress proxy (`cmnd-egress-proxy`)
│   └── docker/                # Container images & smoke-proof fixtures (e.g. `claude-agent/`)
│
├── scripts/                   # Developer build, signing, asset generation, and proof scripts
├── tests/                     # Cross-subsystem unit tests, opt-in integration proofs, and fixtures
├── docs/                      # Unified documentation hub (guides, reference, research, proofs, specs)
└── dist/                      # Gitignored build artifacts (`CMND.app`, `cmnd-egress-proxy`, `cmnd-guest`)
```

---

## `apps/` — Operator Surfaces

Operator UIs own presentation and interaction state only. All policy checks, profile probes, process supervision, and evidence persistence execute inside the Python control plane via `cmnd tui-adapter`.

### `apps/macos/` — Native SwiftUI macOS Client

```text
apps/macos/
├── Package.swift                        # Swift 6 Package manifest (SwiftTerm 1.2.5)
├── Sources/
│   ├── CMNDKit/                      # Reusable Swift 6 protocol client & data models
│   │   ├── Wire.swift                   # Framed line-based JSON-RPC transport serialization
│   │   ├── Transport.swift              # Child process spawning & stdio stream lifecycle
│   │   ├── Launch.swift                 # Absolute path resolution (`CMND_TUI_ADAPTER`, `CMND_REPO`, `uv`)
│   │   ├── AdapterClient.swift          # Async RPC client with request ID matching & bounded timeouts
│   │   ├── JSONValue.swift              # Lossless snake_case JSON tree decoder
│   │   ├── Models.swift                 # Session, Evidence, StageHistoryEntry, SessionMemoryDocument, Approval
│   │   ├── Actions.swift                # LaunchRequest, PipelineStageSpec, CustomPolicyNeedsRequest, PolicyPreviewDocument
│   │   ├── Terminal.swift               # PTY read/write/resize, closeStage, enriched AgentPane model
│   │   ├── TerminalLayout.swift         # Herdr responsive grid math (`PaneGridDimensions`)
│   │   ├── TerminalFilter.swift         # Stateful escape-sequence stream sanitizer
│   │   ├── AgentStream.swift            # Structured streaming output parser (Claude, Codex, Gemini)
│   │   ├── SessionSteps.swift           # Progress step derivation from observed backend state
│   │   └── Labels.swift                 # Truthful isolation tier formatting (`trusted_host`, `docker`, `docker_sandbox`, ...)
│   ├── CMNDApp/                      # Native macOS SwiftUI desktop UI
│   │   ├── CMNDDesktopApp.swift      # App entry point, WindowGroup + Settings scenes, `.preferredColorScheme`
│   │   ├── Theme.swift                  # Apple-native palette tokens, `AppearanceMode`, live `WindowChrome` sync
│   │   ├── AppModel.swift               # `@Observable` state: sessions, pinned chats, nav stacks, sessionMemories
│   │   ├── AppModel+Actions.swift       # Profile probe/connect, single/pipeline launches, policy preview, approvals
│   │   ├── AppModel+Workspace.swift     # Pane close/replay state, search filtering, isolation fallback sync
│   │   ├── Views.swift                  # Antigravity-style Sidebar, TabStrip, SessionView, Inspector (+ `Merkle` tab)
│   │   ├── Harness.swift                # Floating prompt composer, `+` CustomNeedsPopover, Pipeline & `sbx` IsolationMenu
│   │   ├── TerminalPane.swift           # SwiftTerm NSView bridge, responsive PaneGrid, PaneView close/ID headers, Stage Strip
│   │   ├── SettingsView.swift           # General (Appearance picker), Agents, Trust & Safety, Control Plane settings
│   │   ├── Controls.swift               # Reusable Apple-styled pill/action buttons, toast stack, chrome helpers
│   │   ├── Sheets.swift                 # Explicit Trusted-Host acknowledgement sheet, cancel & approval sheets
│   │   ├── TaskList.swift               # Collapsible task checklist UI
│   │   └── Shortcuts.swift              # Menu bar commands & keyboard shortcut cheatsheet (`⌘/`)
│   └── CMNDProbe/                    # Lightweight CLI diagnostic probe over CMNDKit
└── Tests/
    └── CMNDKitTests/                 # 64 Swift XCTest unit tests across client, models, and Herdr grid layout
```

### `apps/tui/` — OpenTUI Terminal Interface

```text
apps/tui/
├── package.json
├── tsconfig.json
└── src/
    ├── index.tsx                        # OpenTUI/React entrypoint (`cmnd tui`)
    ├── app.tsx                          # Command palette, profiles, sessions, approvals, output viewer
    ├── control-plane.ts                 # Versioned stdio adapter TypeScript client
    ├── app.test.tsx                     # UI interaction & palette tests
    └── control-plane.test.ts            # Wire schema contract tests
```

---

## `server/cmnd/` — Python Control Plane

| Group | Modules | Responsibility |
| --- | --- | --- |
| **Control Plane & Wire Boundary** | `control_plane.py`, `stdio.py`, `session.py`, `pty_process.py`, `host_process.py` | Session orchestration, consecutive pipeline `stage_lock` fencing, PTY/subprocess lifecycle, version-1 stdio JSON-RPC server |
| **Policy & Prompt Routing** | `policy.py`, `router.py`, `models.py`, `tasks.py`, `egress_policy.py` | Prompt classification (`WorkKind`), `ExecutionPreset`, `CustomPolicyNeeds`, strict host/port allowlist parsing, local LLM advisory router |
| **Merkle Evidence & Unified Memory** | `merkle.py`, `session_memory.py`, `evidence.py`, `git_context.py` | Incremental SHA-256 Merkle DAG, bounded LRU `_CHUNK_STORE`, `ErrorRecord` tracing, safe `rollback()`, `.cmnd/session_memory.json`, hash-chained `events.jsonl` verification |
| **Isolation Executors & Runtimes** | `wasmtime_executor.py`, `docker_executor.py`, `docker_sandbox_executor.py`, `apple_virtualization.py`, `apple_virtualization_executor.py`, `trusted_host_executor.py`, `agent_containers.py`, `container_runtime.py`, `firecracker_api.py` *(retired)*, `firecracker_executor.py` *(retired)*, `microvm.py` | Backend execution adapters, OrbStack Docker pinning, `sbx` `direct_mount` / `clone` modes & `sbx login` diagnostics, Apple VM vsock transport |
| **Profiles, Secrets & Storage** | `profile.py`, `profiles.py`, `agent_schema.py`, `extensions.py`, `secrets.py`, `workspace.py`, `control_store.py`, `images.py` | CLI discovery & argv rendering, extension SHA-256 manifests, `secrets.env` redaction/injection, secret-excluding copied workspaces, PostgreSQL + pgvector persistence |
| **Diagnostics & Entry** | `cli.py`, `doctor.py`, `host_capabilities.py`, `local_backends.py`, `__init__.py`, `__main__.py` | `cmnd` CLI commands (`run`, `agent`, `tree`, `docker`, `sandbox`, `virtualization`, `evidence verify`, `doctor`, `tui`, `tui-adapter`) |

---

## `runtimes/` — Native Helpers, Guest Agent, Proxy & Docker Assets

```text
runtimes/
├── apple-vm/                 # macOS Swift package (`CMNDAppleVM` + `CMNDAppleVMCore` + entitlements)
│   └── Sources/, Resources/, Tests/
├── guest-agent/              # Static Linux arm64 Go daemon listening on AF_VSOCK inside Apple VMs
│   └── main.go, command.go, protocol.go, vsock_linux.go, vsock_other.go, protocol_test.go
├── egress-proxy/             # Go CONNECT/HTTP allowlisting proxy blocking private/metadata CIDR ranges
│   └── main.go, main_test.go, go.mod
└── docker/
    └── claude-agent/         # Dockerfile, egress-check.js, task.json for isolated Claude proof
```

---

## `scripts/` — Developer Build & Verification Automation

| Script | Output / Purpose |
| --- | --- |
| `scripts/build-cmnd-app.sh` | Compiles `apps/macos` release binary and ad-hoc signs `dist/CMND.app` |
| `scripts/build-docker-egress-proxy.sh` | Cross-compiles static Linux arm64 `dist/cmnd-egress-proxy` |
| `scripts/build-apple-virtualization-helper.sh` | Builds & signs `cmnd-apple-vm` with `com.apple.security.virtualization` |
| `scripts/build-apple-guest-agent.sh` | Cross-compiles static Linux arm64 `dist/cmnd-guest` |
| `scripts/build-apple-assets.sh` | Reproducible OrbStack Ubuntu ARM64 kernel/initrd/rootfs asset builder (`--plan` or `--integration`) |
| `scripts/normalize-apple-kernel.py` | Extracts raw ARM64 `Image` from compressed EFI/PE Ubuntu kernels |
| `scripts/verify-apple-virtualization-helper.sh` | Verifies entitlement signature & executes real Apple VM integration test |
| `scripts/prove-docker-agent.sh` | End-to-end Claude Code Docker allowlisted-egress & evidence verification proof |

---

## `tests/` and `docs/`

- **`tests/`** — `tests/unit/` (37 deterministic unit suites), `tests/integration/` (3 environment-gated real runtime proofs), `tests/fixtures/` (demo repositories & task inputs). See [`TEST.md`](TEST.md).
- **`docs/`** — Unified documentation hub (`docs/README.md`): `docs/guides/` (operator, agent contract, Apple VM assets), `docs/reference/` (glossary, roadmap), `docs/research/` (technical reports & competitor surveys), `docs/proof/` (captured proof transcripts), and `docs/superpowers/` (historical specs, plans, phases, and pickup log).

---

## Runtime & Ignored Local Paths (Never Committed)

| Path | Purpose |
| --- | --- |
| `dist/` | Locally compiled & signed binaries (`CMND.app`, `cmnd-egress-proxy`, `cmnd-guest`) |
| `~/.cmnd/postgres-socket` | Unix domain socket for local PostgreSQL 17 + `pgvector` (no TCP listener) |
| `~/.cmnd/secrets.env` | Operator secrets store (`chmod 600`), injected cleanly per isolated session |
| `<workspace>/.cmnd/session_memory.json` | Live unified Merkle handoff ledger inside disposable session workspaces (excluded from git diffs & Merkle hashes) |
| `<session-evidence-dir>/` | Hash-chained `events.jsonl`, `decision.json`, `git_context.json`, `changes.json`, `panes.json`, `session_memory.json`, `terminal-*.txt`, `stdout.txt`, `stderr.txt`, `result.json` |
