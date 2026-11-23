# Odessus Roadmap & Implementation Status

**Purpose:** Preserve completed milestones, active prerequisites, and intentionally deferred or retired work with clear dependencies and measurable acceptance checks.

---

## Recent Major Delivery (2026-11-23 — `feat/merkle-evidence-unified-memory`)

| Milestone | Key Deliverables | Primary Verification |
| --- | --- | --- |
| **Incremental Merkle DAG & Error Provenance** | Incremental `MerkleTree.update()`, bounded LRU `_CHUNK_STORE` (8,192 entries / 32 MiB), secret-chunk exclusion, `ErrorRecord`, `trace_error()`, safe `rollback()` | [`tests/unit/test_merkle.py`](../../tests/unit/test_merkle.py) |
| **Unified Session Memory & Tree CLI** | `.odessus/session_memory.json` (`SessionMemory`, `StageRecord`, `ErrorProvenance`, `harness_session_id`), `.odessus/` exclusion, `odessus tree trace-error` / `rollback` | [`tests/unit/test_session_memory.py`](../../tests/unit/test_session_memory.py), [`tests/unit/test_cli.py`](../../tests/unit/test_cli.py) |
| **Prompt-Aware Policy & Custom Presets** | `WorkKind`, `ExecutionPreset`, `CustomPolicyNeeds`, `classify_prompt_requirements()`, `decide_with_preset()`, harness focusing & pipeline recommendations | [`tests/unit/test_policy.py`](../../tests/unit/test_policy.py), [`tests/unit/test_router.py`](../../tests/unit/test_router.py) |
| **Docker Sandboxes (`sbx`) & Diagnostics** | `direct_mount` vs `clone` `DockerSandboxMode`, truthful `sbx login` auth diagnostics, explicit `docker` fallback option, `remove_session_sandboxes()`, `--sbx-mode` / `--harness` | [`tests/unit/test_docker_sandbox_executor.py`](../../tests/unit/test_docker_sandbox_executor.py) |
| **Consecutive Multi-Harness Pipelines** | `StageSpec`, single-writer `stage_lock`, singular `session_id` hash-chained evidence, `close_stage()`, `session_launch_pipeline` / `session_stage_close` / `session_memory` / `policy_evaluate` RPCs | [`tests/unit/test_control_plane.py`](../../tests/unit/test_control_plane.py), [`tests/unit/test_stdio.py`](../../tests/unit/test_stdio.py) |
| **Native macOS UI Overhaul (`apps/macos/`)** | Apple-native Light / Dark / Auto theme sync (SwiftUI + `WindowChrome` + SwiftTerm), Antigravity-style sidebar & floating composer (`+` Custom Needs), Herdr auto-layout grid + close/replay preserving `harnessSessionId`, Inspector `Merkle` tab | [`apps/macos/Tests/OdessusKitTests/`](../../apps/macos/Tests/OdessusKitTests), `./scripts/build-odessus-app.sh` |

---

## Scope Freeze & Proof Milestones (2026-11-20)

1. **Docker allowlisted egress proof (completed, archived in [`docs/proof/`](../proof)):** Claude Code executed inside an OrbStack container reaching only `api.anthropic.com:443` via the static egress proxy, with `CLAUDE_CODE_OAUTH_TOKEN` injected from `~/.odessus/secrets.env` without appearing in evidence.
2. **Secret-leak hardening (completed):** Structured redaction before JSON/text serialization, exclusion of secret-named files from copied workspaces and Merkle chunking, and strict env allowlist (`ODESSUS_TRUSTED_HOST_ENV_ALLOW`) for trusted-host children.
3. **Tamper-evident evidence (completed):** Hash-chained `events.jsonl` pinning artifact SHA-256 digests, verified offline via `odessus evidence verify <session-dir>`.

| Retired / Paused Area | Status | Notes |
| --- | --- | --- |
| Hyper-V / WSL2 execution | Paused | Deferred until cross-platform Windows supervisor work resumes |
| Firecracker (local/remote KVM) | Retired | Unrouted in policy/runtime selection; legacy code retained in `server/odessus/firecracker_*.py` and `tests/unit/test_firecracker_*.py` |

---

## Deferred & Follow-On Work Registry

| Item | Status | Dependency | Acceptance Check |
| --- | --- | --- | --- |
| Global extension promotion | Deferred | Per-profile versioned manifests | Operator reviews diff, promotes one extension to global target, can roll back, and receives hash-chained evidence |
| Automated skill/MCP acquisition | Deferred | Trust/source policy, digest verification | Download source, digest, profile diff, and rollback individually approved and recorded |
| Provider authentication status UI | Deferred | Non-destructive CLI auth probes | UI distinguishes authenticated, unauthenticated, unavailable, and unknown without storing credentials |
| Brokered capability tools | Deferred | Enforceable tool protocol for child CLIs | Child cannot execute sensitive tool call without scoped operator approval |
| Light SQLite MVP control store | Planned | Schema parity with PostgreSQL store | Optional standalone local store fallback while keeping `pgvector` support cleanly separated |
| Live `sbx` real-daemon proof | Environment-gated | `sbx` CLI installed, signed in (`sbx login`), strict global policy | Harmless command completes in `docker_sandbox`, evidence records `docker_sandbox`, wildcard policy blocks fail-closed |
| Apple Virtualization real VM proof | Environment-gated | Signed `odessus-apple-vm`, ARM64 `Image` + `rootfs.ext4`, guest agent | `ODESSUS_APPLE_VIRTUALIZATION_INTEGRATION=1 scripts/verify-apple-virtualization-helper.sh` passes end-to-end |
| pgvector chunk embedding & retrieval | Deferred | Persistent chunk store + local embedding adapter | Retrieval augments context without ever influencing policy authorization |
| herdr daemon socket bridge | Planned | Persistent session daemon | `herdr` pane status syncs cleanly (`working`, `blocked`, `done`) over Unix socket without mislabeling `trusted_host` as isolated |
| Linux & Windows supervisors | Deferred | Platform-specific process-group lifecycle | Process-group cancellation, recovery, and permission boundaries pass per OS |

---

## Current Hardware & Environment Decisions

- **Apple Silicon macOS (`apple_virtualization`)**: Chosen as the local VM boundary instead of remote nested-VM KVM hosts (`Contabo VPS` lacked `/dev/kvm` and VMX/SVM flags).
- **Local PostgreSQL 17 + `pgvector`**: Runs strictly on `~/.odessus/postgres-socket` with TCP listening disabled (`show listen_addresses;` returns empty string).
- **Container runtime (`orbstack`)**: Explicit `orbstack` Docker context prioritized without altering the operator's global Docker CLI configuration.

## Related Design Records

- [`docs/superpowers/specs/2026-11-23-merkle-session-evidence-unified-memory-design.md`](../superpowers/specs/2026-11-23-merkle-session-evidence-unified-memory-design.md)
- [`docs/superpowers/plans/2026-11-23-merkle-session-evidence-unified-memory-plan.md`](../superpowers/plans/2026-11-23-merkle-session-evidence-unified-memory-plan.md)
- [`docs/superpowers/specs/2026-11-13-sandboxes-indexing-pr-aware-supervision-design.md`](../superpowers/specs/2026-11-13-sandboxes-indexing-pr-aware-supervision-design.md)
- [`docs/superpowers/specs/2026-09-16-local-docker-allowlisted-egress-design.md`](../superpowers/specs/2026-09-16-local-docker-allowlisted-egress-design.md)
- [`docs/superpowers/specs/2026-08-27-trusted-host-control-plane-mvp.md`](../superpowers/specs/2026-08-27-trusted-host-control-plane-mvp.md)
