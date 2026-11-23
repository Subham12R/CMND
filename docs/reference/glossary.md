# Odessus Glossary & Architectural Terms

Shared vocabulary used across the Python control plane (`server/odessus/`), CLI, OpenTUI (`apps/tui/`), and native macOS SwiftUI app (`apps/macos/`).

---

## Core Execution & Supervision Terms

- **Odessus** — The local execution and supervision plane for repository work initiated by coding-agent CLIs. It owns deterministic policy, disposable workspaces, evidence capture, and runtime selection separately from the agent CLI that proposes work.
- **Control plane** — The operator-owned local Python module (`server/odessus/control_plane.py`) owning session lifecycle, agent profiles, approvals, pipeline stage fencing, evidence references, and PostgreSQL-backed durable state.
- **Control store** — The local PostgreSQL 17 database (`~/.odessus/postgres-socket`) with the `pgvector` extension that stores transactional control-plane state (`control_store.py`). Vectors are reserved for similarity retrieval later, never authorization.
- **Native macOS app (`apps/macos/`)** — The SwiftUI macOS operator app (`OdessusKit` + `OdessusApp`) communicating with the Python control plane exclusively over version-1 stdio JSON-RPC (`tui-adapter`). It holds no policy logic of its own.
- **OpenTUI (`apps/tui/`)** — The Bun/React terminal user interface over the exact same stdio adapter boundary (`odessus tui`).
- **Agent CLI profile** — An operator-selected reference to an already installed and locally authenticated coding-agent executable (`claude`, `codex`, `gemini`, `opencode`, `pi`, `agy`, or a registered custom CLI). Contains metadata and tokenized launch arguments only, never provider credentials.
- **Managed session** — One Odessus-owned execution lifecycle identified by a singular `session_id`, with a disposable copied workspace, hash-chained evidence directory, cancellation ownership, and durable control-store state.
- **Trusted-host session (`trusted_host`)** — A managed session running with the operator's normal macOS permissions. It runs inside a copied workspace, **not** a sandbox or isolation boundary, and requires explicit operator confirmation.
- **Capability request & approval grant** — A typed, expiring request from a session for a guarded capability, bound to an explicit operator allow/deny decision with scope and expiry.
- **Extension** — A local, versioned `skill` or `mcp` manifest registered cleanly per profile via SHA-256 digest without mutating global tool state.

---

## Merkle Session Evidence & Consecutive Pipelines

- **Merkle fingerprint (`server/odessus/merkle.py`)** — Domain-separated SHA-256 tree over a workspace using `(st_mtime_ns, st_size)` incremental subtree updates, line-bounded chunk deduplication in a bounded LRU `_CHUNK_STORE`, and traversal-safe rollback. Secret-named files (`.env`, `.pem`, private keys, etc.) and `.odessus/` / `.git/` directories are excluded from content chunking.
- **Unified session memory (`.odessus/session_memory.json`)** — Workspace-local handoff ledger (`server/odessus/session_memory.py`) automatically updated between pipeline stages so consecutive harnesses read completed stages, cumulative diffs, `merkle_root`, and `error_provenance` directly from disk without prompt-context dumping.
- **Error provenance (`ErrorRecord` / `ErrorProvenance`)** — Failure linkage pinning a non-zero stage exit code directly to culprit file paths and line-bounded Merkle chunk digests (`odessus tree trace-error`) so subsequent stages or operators know what broke before investigating.
- **Consecutive stage pipeline (`StageSpec`)** — Multiple harnesses running sequentially inside a singular `session_id` under single-writer `stage_lock` fencing, writing hash-chained checkpoints (`events.jsonl`, `panes.json`, `session_memory.json`) and tracking per-stage `harness_session_id`s for close/replay preservation.

---

## Isolation Backends & Prompt-Aware Policy

- **Isolation mode** — Evidence label describing actual execution strength: `wasmtime`, `docker`, `docker_sandbox`, `apple_virtualization`, `hyperv`, `wsl2`, `trusted_host`, or retired `firecracker`. Odessus always labels the boundary that actually ran and blocks instead of silently downgrading.
- **Prompt-aware policy engine (`server/odessus/policy.py`)** — Deterministic classifier (`classify_prompt_requirements()`) mapping prompts into `WorkKind` categories (`read_only`, `workspace_edit`, `network_sync`, `execution`, `full_trusted`), synthesizing required provider/package domains and applying explicit `ExecutionPreset` or `CustomPolicyNeeds`.
- **Docker allowlisted egress (`docker`)** — Hardened OrbStack-first container execution on an internal Docker network where outbound connections are only permitted through a static Go CONNECT egress proxy (`runtimes/egress-proxy`) to explicitly allowlisted `host:port` destinations, with secrets injected via `secrets.py`.
- **Docker Sandboxes (`docker_sandbox`)** — Per-session `sbx` microVM supporting `direct_mount` and `clone` workspace modes (`DockerSandboxMode`), truthful `sbx login` diagnostics (`SandboxReport`), session/harness labels for cleanup, and explicit operator-consented container fallback when unavailable.
- **Apple Virtualization (`apple_virtualization`)** — Opt-in local ARM64 Linux VM boundary driven by the entitled Swift helper (`runtimes/apple-vm`) communicating over `AF_VSOCK` + `virtio-fs` with the Go guest agent (`runtimes/guest-agent`), without a guest network device.
- **Container runtime** — The Docker-compatible daemon selected without changing global Docker context (`orbstack` prioritized when running; another reachable Docker daemon as fallback).
