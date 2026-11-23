# Odessus Implementation Progress & TODO

**Branch:** `feat/merkle-evidence-unified-memory`  
**Current Commit:** `59e4b9c` (`feat(memory): add unified session_memory.json and tree inspection CLI`)  
**Design Spec:** [`docs/superpowers/specs/2026-11-23-merkle-session-evidence-unified-memory-design.md`](docs/superpowers/specs/2026-11-23-merkle-session-evidence-unified-memory-design.md)  
**Implementation Plan:** [`docs/superpowers/plans/2026-11-23-merkle-session-evidence-unified-memory-plan.md`](docs/superpowers/plans/2026-11-23-merkle-session-evidence-unified-memory-plan.md)  
**Test Suite Status:** 412 passed, 8 subtests passed, 0 failures (Python) · 58 passed, 0 failures (Swift)

---

## Current Status: PAUSED

Execution is currently paused per operator request. Below is the full status breakdown of what is completed and what remains to be executed.

---

## Completed Tasks

### Task 1: Incremental Merkle DAG, Chunk Deduplication, and Error Provenance
- [x] **Incremental Subtree Updates**: Added `MerkleTree.update(new_root)` with `(st_mtime_ns, st_size)` comparison to bypass re-reading and hashing unchanged files, returning `(new_tree, diff)`.
- [x] **Chunk Deduplication & Content Cache**: Line-bounded content chunk store (`chunk_text`, `_CHUNK_STORE`) preventing redundant SHA-256 computations.
- [x] **Error Provenance**: Added `ErrorRecord` dataclass and `MerkleTree.trace_error(error_paths)` resolving file paths to content chunk digests in deterministic order.
- [x] **Safe Rollback**: Implemented `MerkleTree.rollback(...)` supporting targeted and full workspace recovery:
  - Preserves `.env` and all secrets matching `SECRET_FILE_PATTERNS`.
  - Preserves `.odessus`, `.git`, `node_modules`, and all `DEFAULT_EXCLUDED_DIRECTORIES`.
  - Safely cleans directory-file conflicts with `safe_remove_directory`.
  - Normalizes root paths (`"."`, `""`) safely.
- [x] **Test Suite**: 25 unit tests in `tests/unit/test_merkle.py` passing cleanly.
- [x] **Commits**: `f7915e9`, `c76e36c`, `3b3f39d`.
- [x] **Review**: Approved and verified clean by Task 1 Re-Reviewer.

### Task 2: Unified Session Memory (`.odessus/session_memory.json`) and CLI Inspection
- [x] **Session Memory Module (`server/odessus/session_memory.py`)**:
  - Implemented `SessionMemory`, `StageRecord`, `ErrorProvenance` data structures.
  - Workspace synchronization: `SessionMemory.save()` writes to `workspace/.odessus/session_memory.json`, and `SessionMemory.load()` deserializes.
  - Snapshot persistence: `save_tree_snapshot()` and `load_tree_snapshot()`.
  - Safety guarantee: `.odessus/` is permanently excluded from Merkle trees and git change evidence.
- [x] **MerkleTree Serialization**: Added `to_dict()` and `from_dict()` on `MerkleTree`.
- [x] **CLI Subcommands (`server/odessus/cli.py`)**:
  - `odessus tree trace-error`: Outputs exact culprit files, chunk hashes, and stage failure excerpt.
  - `odessus tree rollback`: Reverts workspace files or subtrees to prior Merkle root.
- [x] **Test Suite**: 13 unit tests in `tests/unit/test_session_memory.py` passing cleanly.
- [x] **Commit**: `59e4b9c`.

---

## Remaining Tasks (TODO)

### Task 2: Review Gate
- [ ] Complete code review gate for Task 2 and append completion to SDD ledger.

### Task 3: Dynamic Prompt-Aware Policy Engine & Custom Mode Presets
- [ ] **Prompt Requirements Classifier (`server/odessus/policy.py`)**:
  - Implement `classify_prompt_requirements(prompt: str) -> TaskRequirements`: semantic extraction of operation kind (`READ_ONLY`, `WORKSPACE_EDIT`, `EXECUTION`, `NETWORK_SYNC`), network access, and sensitivity.
- [ ] **Adaptive Policy Resolution**:
  - Eliminate rigid rejections: synthesize domain allowlists for network tasks and provide 1-click approvals for high-risk operations.
- [ ] **Custom Mode Presets & Harness Focusing (`server/odessus/models.py`)**:
  - Support `ExecutionPreset`: `AUTO_ROUTE`, `STAGE_PIPELINE`, `DOCKER_SANDBOX`, `CONTAINER_DOCKER`, `AIRGAPPED`, `TRUSTED_HOST`.
  - Support user-selected harness pinning (focus on Claude, Codex, OpenCode, etc.).
- [ ] **Tests**: Unit tests in `tests/unit/test_policy.py`.

### Task 4: Docker Sandboxes (`sbx`) Sandboxing & Execution Selection
- [ ] **Mount vs Clone Modes (`server/odessus/docker_sandbox_executor.py`)**:
  - Support `direct-mount` and `clone` execution isolation options.
- [ ] **Actionable Diagnostics & Fallback**:
  - Truthful diagnosis when `sbx` is unauthenticated (`sbx login required` with actionable command).
  - Provide graceful, user-consented fallback to container isolation (`docker`).
- [ ] **Lifecycle Labelling**:
  - Ensure all sandbox containers and microVMs are labelled with `odessus.session=<id>` and `odessus.harness=<name>` for leak-free cleanup.
- [ ] **Tests**: Unit tests in `tests/unit/test_docker_sandbox_executor.py`.

### Task 5: Consecutive Multi-Harness Pipeline Orchestrator & Workspace Fencing
- [ ] **Single-Writer Workspace Fencing (`server/odessus/control_plane.py`)**:
  - Add `stage_lock` per session so consecutive harnesses never overlap or clobber workspace files.
- [ ] **Stage Pipeline State Machine**:
  - Sequential execution: Stage 1 runs $\rightarrow$ Merkle delta checkpoint $\rightarrow$ `.odessus/session_memory.json` updated $\rightarrow$ Stage 2 takes over in same working copy.
- [ ] **Singular Session ID & Evidence Chaining**:
  - Entire pipeline shares one singular `session_id`.
  - Multi-stage event log in `events.jsonl` and stage history in `panes.json`.
- [ ] **Stage Closing & History Persistence**:
  - Implement `close_stage`: cleanly stops PTY, flushes transcript, updates memory, and unblocks pipeline.
  - Stdio RPC methods: `session_launch_pipeline`, `session_stage_close`, `session_memory_get`.
- [ ] **Tests**: Unit tests in `tests/unit/test_control_plane.py` and `tests/unit/test_stdio.py`.

### Task 6: Native Apple-Aesthetic macOS UI Overhaul & Herdr Terminal Auto-Layout
- [ ] **Theme System & Appearance Toggle (`odessus-app/Sources/OdessusApp/Theme.swift`)**:
  - Add explicit Light Mode, Dark Mode, and System Sync appearance toggle.
  - Semantic macOS system materials (`.ultraThinMaterial`), border opacity, and dynamic colors.
- [ ] **Antigravity-Style Sidebar (`odessus-app/Sources/OdessusApp/Views.swift`)**:
  - Window traffic lights inset, Back/Forward navigation, Search bar, and `+ New Conversation` button.
  - Projects disclosure tree with multi-session conversation rows, relative timestamps (`now`, `10m ago`), activity indicator dots, and hover context menus (Pin, Rename, Close).
- [ ] **Herdr-Style Terminal Grid (`odessus-app/Sources/OdessusApp/TerminalPane.swift`)**:
  - Dynamic responsive auto-layout: 1 pane (full), 2 panes (50/50), 3–4 panes (2×2), 5–6 panes (3×2).
  - In-pane header with status dot, harness name, and **close button (`xmark`)** with smooth auto-reflow animation (`withAnimation(Motion.snappy)`).
- [ ] **Stage History Replay**:
  - Top stage history strip allowing instant replay of closed stage transcripts and Merkle diffs.
- [ ] **Floating Prompt Composer (`odessus-app/Sources/OdessusApp/Harness.swift`)**:
  - Floating rounded container with pill row: `+` action button, Model selection pill (`Claude 3.7 Sonnet ∨`), Mode pill (`Stage Pipeline ∨` / `sbx MicroVM ∨`), and submit button.
- [ ] **Tests & Verification**:
  - Swift unit tests in `odessus-app/Tests/OdessusKitTests/`.
  - App build verification with `scripts/build-odessus-app.sh`.

### Final Review & Verification
- [ ] Run complete Python test suite (`uv run --with pytest python -m pytest tests -q`).
- [ ] Run complete Swift package test suite (`cd odessus-app && swift test`).
- [ ] Verify evidence verification passes (`odessus evidence verify`).
- [ ] Full branch review and merge readiness.
