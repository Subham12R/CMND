# Odessus Context

## Glossary

- **Odessus** — the local execution and supervision plane for repository work initiated by coding-agent CLIs.
- **Control plane** — the operator-owned local module that owns session state, profile state, approvals, evidence references, and PostgreSQL-backed durable state.
- **TUI** — the local terminal user interface over the control plane. It is the Phase 1 operator platform, not a policy engine.
- **Agent CLI profile** — an operator-selected reference to an already installed and locally authenticated coding-agent executable. It contains metadata and launch arguments, never provider credentials.
- **Managed session** — one Odessus-owned execution lifecycle with a copied workspace, durable state, evidence, and cancellation ownership.
- **Trusted-host session** — a managed session running with the operator's ordinary macOS permissions. It is not an isolated executor.
- **Capability request** — a typed, expiring request from a cooperative session for an Odessus-mediated action.
- **Approval grant** — an operator decision bound to one capability request, session, scope, and expiry.
- **Extension** — a local, versioned skill or MCP manifest registered with Odessus for a compatible agent profile. Global promotion is not an MVP capability.
- **Native app** — the SwiftUI macOS client in `odessus-app/`. It is a second operator surface over the same versioned stdio adapter as the TUI and never decides policy.
- **Docker sandbox** — a per-session Docker Sandboxes (`sbx`) microVM with its own kernel and Docker engine; labeled `docker_sandbox`, never `docker`. Its network policy is global to the host, so Odessus verifies it and never edits it.
- **Merkle fingerprint** — a SHA-256 tree over a workspace used for incremental indexing and change evidence; it records paths and hashes, never contents, and never authorizes anything.
- **Git context** — the commit, base ref, merge-base and (optionally) pull-request stack a session started from.
- **Isolation mode** — the evidence label describing actual execution strength, such as `wasmtime`, `docker`, `docker_sandbox`, `apple_virtualization`, `hyperv`, `wsl2`, `trusted_host`, or retained `firecracker`; the label always names the backend that actually ran.
- **Control store** — the local PostgreSQL database with the pgvector extension that owns transactional control-plane state. pgvector is for later similarity retrieval, never authorization.
- **Execution target** — the operator-visible requested executor: Wasmtime for bounded analysis, OrbStack-first Docker for isolated offline native commands, Apple Virtualization.framework for ARM64 Linux VMs, deferred local Hyper-V/WSL2 VMs on Windows, or trusted host for a connected local agent CLI.
- **Container runtime** — the Docker-compatible daemon selected without changing global context. A running OrbStack instance has priority; Docker Desktop or another compatible daemon is fallback.
