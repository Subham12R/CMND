# Odessus Implementation Progress & TODO

**Branch:** `feat/merkle-evidence-unified-memory`  
**Latest Code Commit:** `ef463fa` (`feat(app): apple-aesthetic UI overhaul, light/dark toggle, herdr auto-layout, and Merkle inspector`)  
**Design Spec:** [`docs/superpowers/specs/2026-11-23-merkle-session-evidence-unified-memory-design.md`](docs/superpowers/specs/2026-11-23-merkle-session-evidence-unified-memory-design.md)  
**Implementation Plan:** [`docs/superpowers/plans/2026-11-23-merkle-session-evidence-unified-memory-plan.md`](docs/superpowers/plans/2026-11-23-merkle-session-evidence-unified-memory-plan.md)  
**Test Suite Status:** `442 passed, 5 skipped, 8 subtests passed` (Python `pytest tests -q`) · `64 passed, 0 failures` (Swift `OdessusKitTests`) · `dist/Odessus.app` built & strictly codesigned

---

## Current Status: COMPLETE

All 6 planned tasks are implemented, verified, and committed on `feat/merkle-evidence-unified-memory`.

---

## Completed Tasks

### Task 1: Incremental Merkle DAG, Chunk Deduplication, and Error Provenance
- [x] **Incremental Subtree Updates (`server/odessus/merkle.py`)**: Added `MerkleTree.update()` with `(st_mtime_ns, st_size)` comparison to skip unchanged files and return `(new_tree, diff)`.
- [x] **Chunk Deduplication & Bounded Cache**: Line-bounded content chunking (`chunk_text`, LRU `_CHUNK_STORE` capped at `8192` entries / `32 MiB`) with secret-file chunk exclusion.
- [x] **Error Provenance & Safe Rollback**: Added `ErrorRecord`, `MerkleTree.trace_error()`, and `MerkleTree.rollback()` (preserving `.env` / `SECRET_FILE_PATTERNS`, `.odessus`, `.git`, `DEFAULT_EXCLUDED_DIRECTORIES`, and normalized paths).
- [x] **Commits**: `f7915e9`, `c76e36c`, `3b3f39d`, `0625542`.

### Task 2: Unified Session Memory (`.odessus/session_memory.json`) and CLI Inspection
- [x] **Session Memory Module (`server/odessus/session_memory.py`)**: Implemented `SessionMemory`, `StageRecord` (with `harness_session_id` and `pane_id`), `ErrorProvenance`, `save_tree_snapshot()`, and `load_tree_snapshot()`. Excluded `.odessus/` in `server/odessus/workspace.py`.
- [x] **CLI Subcommands (`server/odessus/cli.py`)**: Added `odessus tree trace-error` and `odessus tree rollback`.
- [x] **Commits**: `59e4b9c`, `0625542`.

### Task 3: Dynamic Prompt-Aware Policy Engine & Custom Mode Presets
- [x] **Prompt Requirements Classifier (`server/odessus/policy.py`, `server/odessus/models.py`)**: Added `WorkKind`, `ExecutionPreset`, `CustomPolicyNeeds`, `PromptPolicyAssessment`, `classify_prompt_requirements()`, and `decide_with_preset()`.
- [x] **Prompt-Aware Router (`server/odessus/router.py`)**: Added `recommend_profile_for_prompt()` and `recommend_pipeline_for_prompt()` supporting harness focusing and multi-harness pipelines.
- [x] **Commit**: `77f29b8`.

### Task 4: Docker Sandboxes (`sbx`) Selection & Diagnostics
- [x] **Mount vs Clone Modes (`server/odessus/docker_sandbox_executor.py`, `server/odessus/agent_containers.py`)**: Added `DockerSandboxMode` (`direct_mount`, `clone`), `SandboxReport` auth/install diagnostics (`sbx login`), `docker` container fallback metadata (`sbx_option()`), and `remove_session_sandboxes()`.
- [x] **CLI Support (`server/odessus/cli.py`)**: Added `--sbx-mode` and `--harness` flags.
- [x] **Commit**: `660fb5d`.

### Task 5: Consecutive Multi-Harness Pipeline Orchestrator & Workspace Fencing
- [x] **Single-Writer Workspace Fencing & Pipeline (`server/odessus/control_plane.py`)**: Added `StageSpec`, per-session `stage_lock`, sequential execution under one singular `session_id`, live Merkle checkpoints into `.odessus/session_memory.json` + evidence `events.jsonl` / `panes.json`, `close_stage()`, `_launch_docker_sandbox()`, and `harness_session_id` tracking.
- [x] **Stdio RPC Surface (`server/odessus/stdio.py`)**: Added `session_launch_pipeline`, `session_stage_close`, `session_memory`, and `policy_evaluate`, and extended `session_launch`, `isolation_options`, and `session_evidence`.
- [x] **Commit**: `a49b30c`.

### Task 6: Native Apple-Aesthetic macOS UI Overhaul & Herdr Terminal Auto-Layout
- [x] **Theme & Appearance Toggle (`odessus-app/Sources/OdessusApp/Theme.swift`, `OdessusDesktopApp.swift`, `SettingsView.swift`)**: Added `AppearanceMode` (`Auto` / `Light` / `Dark`), Apple-native Light & Dark palettes, synchronized `WindowChrome` and SwiftTerm colors, header/footer toggles, and segmented Appearance picker in Settings (plus updated Trust & safety isolation copy).
- [x] **Antigravity Sidebar & Floating Composer (`odessus-app/Sources/OdessusApp/Views.swift`, `Harness.swift`)**: Traffic-light-aligned `<` / `>` Back/Forward navigation, Search filter, `+ New Conversation`, `Pinned Conversations`, collapsible `Projects`, `+` Custom Needs popover (presets, `sbx` `direct_mount` / `clone`, allowlisted hosts, ordered consecutive pipeline builder, policy preview), and updated `IsolationMenu` (Mac / Docker / Docker `sbx` MicroVM + Docker fallback).
- [x] **Herdr Terminal Grid, Close/Replay & Merkle Inspector (`odessus-app/Sources/OdessusKit/TerminalLayout.swift`, `Models.swift`, `Terminal.swift`, `Actions.swift`, `TerminalPane.swift`, `Views.swift`)**: Responsive `PaneGridDimensions` (1 full, 2 split, 3 `[2,1]` full-width bottom, 4 2×2, 5–6 3×2), per-pane close buttons (`xmark`) with reflow animations, Stage History Strip & closed-terminal summary retaining `harnessSessionId` and replayable transcripts, and Inspector `Merkle` tab (Merkle root, Error Provenance, Stage Hash Chain).
- [x] **Commit**: `ef463fa`.

### Final Verification Runs (Observed after Final Code Commit `ef463fa`)
- [x] Python unit/integration suite: `uv run --with pytest python -m pytest tests -q` -> `442 passed, 5 skipped, 8 subtests passed in 12.03s` (includes `tests/unit/test_evidence_integrity.py` verifying hash-chained evidence & CLI exit codes and `tests/unit/test_control_plane.py` verifying `verify_evidence`).
- [x] Swift package tests: `cd odessus-app && swift test` -> `64 tests, with 0 failures (0 unexpected)`.
- [x] macOS release bundle: `./scripts/build-odessus-app.sh` -> built and strictly codesigned `dist/Odessus.app`.
- [x] Diff hygiene check: `git diff --check` -> exited `0`.
