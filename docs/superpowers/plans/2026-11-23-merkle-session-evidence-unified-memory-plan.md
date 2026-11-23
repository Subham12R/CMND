# Merkle Session Evidence, Unified Memory, Consecutive Pipelines, Policy Engine, and Apple-Aesthetic UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build an end-to-end multi-harness orchestration system where Merkle session evidence and unified memory connect models, errors are traced directly from the tree, consecutive stages execute without file overlap in singular sessions, Docker sbx sandboxing & dynamic prompt policies adapt to user needs, and the native macOS app receives an Apple-aesthetic overhaul with Herdr-style auto-layouting terminals and light/dark mode.

**Architecture:** 
1. **Incremental Merkle DAG (`merkle.py`)**: Delta subtree hashing, chunk content deduplication, and root-to-leaf error provenance with rollback.
2. **Unified Session Memory (`session_memory.py`)**: Automatically maintains `.odessus/session_memory.json` in the workspace root at stage boundaries.
3. **Dynamic Policy & sbx Sandboxing (`policy.py`, `docker_sandbox_executor.py`)**: Evaluates prompt semantics to derive task requirements and mode presets (`auto_route`, `stage_pipeline`, `docker_sandbox`, `docker`, `airgapped`, `trusted_host`) with actionable sbx diagnostics and container fallback.
4. **Consecutive Multi-Harness Pipeline Orchestrator (`control_plane.py`, `stdio.py`)**: Enforces single-writer workspace fencing across sequential stages in a singular session ID, preserving hash-chained evidence and transcript replay across closed terminals.
5. **Apple-Aesthetic macOS UI (`OdessusApp`, `OdessusKit`)**: Antigravity-style sidebar (Projects tree with multi-session conversation history), Herdr-style responsive terminal grid with smooth auto-reflow and in-pane close buttons, stage history replay, floating pill composer, and Light/Dark appearance toggle.

**Tech Stack:** Python 3.12 (standard library, `pytest`, `uv`), Swift 6 / SwiftUI (AppKit, SwiftTerm, async/await), Docker / `sbx` CLI.

## Global Constraints

- **Merkle tree records paths and hashes only, never file contents.**
- **`.odessus/` directory is excluded from change evidence, git status, and PR diffs.**
- **All session stages share a singular `session_id` and hash-chained `events.jsonl`.**
- **Single-writer workspace locking: only one harness process can write to the working copy at a time.**
- **Docker sandboxes (`sbx`) are isolated microVMs, labelled with `odessus.session=<id>`.**
- **Native macOS app uses SF Pro, SF Mono, system materials (`.ultraThinMaterial`), and supports both Light and Dark modes.**

---

### Task 1: Incremental Merkle DAG, Chunk Deduplication, and Error Provenance

**Files:**
- Modify: `server/odessus/merkle.py`
- Modify: `tests/unit/test_merkle.py`

**Interfaces:**
- Consumes: `merkle.py:MerkleTree`, `merkle.py:TreeDiff`, `merkle.py:chunk_text`
- Produces: 
  - `MerkleTree.update(new_root: Path) -> tuple[MerkleTree, TreeDiff]`: Incremental subtree re-hashing comparing `mtime` and child digests.
  - `ErrorRecord(failed_stage: int, culprit_paths: tuple[str, ...], culprit_chunks: tuple[str, ...], error_excerpt: str, exit_code: int)`
  - `MerkleTree.trace_error(error_paths: tuple[str, ...]) -> tuple[str, ...]`: Resolves culprit paths to specific chunk hashes.
  - `MerkleTree.rollback(target_tree: MerkleTree, workspace_root: Path, relative_path: str | None = None) -> None`: Reverts workspace files to match a prior Merkle root.

- [ ] **Step 1: Write the failing tests for incremental update, error tracing, and rollback**

Add tests to `tests/unit/test_merkle.py`:
```python
def test_incremental_update_matches_full_build(self):
    before = MerkleTree.build(self.root)
    # Edit one file
    (self.root / "sub" / "leaf.txt").write_text("modified content", encoding="utf-8")
    incremental, diff = before.update(self.root)
    full = MerkleTree.build(self.root)
    self.assertEqual(incremental.root_hash, full.root_hash)
    self.assertEqual(diff.modified, ("sub/leaf.txt",))

def test_error_provenance_and_trace(self):
    tree = MerkleTree.build(self.root)
    culprit_chunks = tree.trace_error(("sub/leaf.txt",))
    self.assertTrue(len(culprit_chunks) > 0)

def test_rollback_to_prior_tree(self):
    before = MerkleTree.build(self.root)
    (self.root / "sub" / "leaf.txt").write_text("broken syntax", encoding="utf-8")
    after = MerkleTree.build(self.root)
    self.assertNotEqual(before.root_hash, after.root_hash)
    # Rollback
    before.rollback(self.root, "sub/leaf.txt")
    reverted = MerkleTree.build(self.root)
    self.assertEqual(before.file_hash("sub/leaf.txt"), reverted.file_hash("sub/leaf.txt"))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --with pytest python -m pytest tests/unit/test_merkle.py::MerkleTreeTests::test_incremental_update_matches_full_build -v`  
Expected: FAIL with `AttributeError: 'MerkleTree' object has no attribute 'update'`

- [ ] **Step 3: Implement incremental update, error tracing, and rollback in `merkle.py`**

In `server/odessus/merkle.py`:
- Add `ErrorRecord` dataclass.
- Add `_mtime_cache` or directory compare in `MerkleTree.update()`: compare directory entries and descend only when child entries or hashes differ.
- Implement `trace_error(error_paths)`: returns the content chunk hashes for the specified paths.
- Implement `rollback(workspace_root, relative_path=None)`: restores files from their recorded state or deletes added files.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --with pytest python -m pytest tests/unit/test_merkle.py -v`  
Expected: PASS with all tests passing.

- [ ] **Step 5: Commit**

```bash
git add server/odessus/merkle.py tests/unit/test_merkle.py
git commit -m "feat(merkle): add incremental subtree updates, error tracing, and rollback"
```

---

### Task 2: Unified Session Memory (`.odessus/session_memory.json`) and CLI Inspection

**Files:**
- Create: `server/odessus/session_memory.py`
- Modify: `server/odessus/cli.py`
- Create: `tests/unit/test_session_memory.py`

**Interfaces:**
- Consumes: `merkle.py:MerkleTree`, `merkle.py:ErrorRecord`, `merkle.py:TreeDiff`
- Produces:
  - `SessionMemory(session_id, objective, merkle_root, active_stage, stage_history, cumulative_diff, error_provenance)`
  - `SessionMemory.save(workspace_root: Path) -> Path`
  - `SessionMemory.load(workspace_root: Path) -> SessionMemory | None`
  - CLI commands: `odessus tree trace-error`, `odessus tree rollback`

- [ ] **Step 1: Write failing tests for SessionMemory serialization, workspace sync, and CLI commands**

In `tests/unit/test_session_memory.py`:
```python
import unittest
from pathlib import Path
import tempfile
from odessus.session_memory import SessionMemory, StageRecord, ErrorProvenance

class SessionMemoryTests(unittest.TestCase):
    def test_save_and_load_session_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            mem = SessionMemory(
                session_id="test-session-123",
                objective="Add auth module",
                merkle_root="abc1234",
                active_stage={"index": 1, "profile_name": "claude", "status": "running"},
                stage_history=[
                    StageRecord(index=0, profile_name="plan", status="completed", exit_code=0,
                                root_before="r0", root_after="r1", modified_paths=("auth.py",))
                ],
                cumulative_diff={"added": [], "modified": ["auth.py"], "removed": []},
                error_provenance=ErrorProvenance(
                    has_error=True, failed_stage=0, culprit_paths=("auth.py",),
                    culprit_chunk_hashes=("h1",), error_excerpt="SyntaxError", exit_code=1
                )
            )
            saved_path = mem.save(ws)
            self.assertTrue(saved_path.exists())
            loaded = SessionMemory.load(ws)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.session_id, "test-session-123")
            self.assertEqual(loaded.merkle_root, "abc1234")
            self.assertTrue(loaded.error_provenance.has_error)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --with pytest python -m pytest tests/unit/test_session_memory.py -v`  
Expected: FAIL with `ModuleNotFoundError: No module named 'odessus.session_memory'`

- [ ] **Step 3: Implement `session_memory.py` and CLI subcommands in `cli.py`**

- In `server/odessus/session_memory.py`: define dataclasses `StageRecord`, `ErrorProvenance`, `SessionMemory`, `save()`, `load()`, and ensure `.odessus/` is hidden/excluded.
- In `server/odessus/cli.py`: add subcommands `odessus tree trace-error` and `odessus tree rollback`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --with pytest python -m pytest tests/unit/test_session_memory.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add server/odessus/session_memory.py server/odessus/cli.py tests/unit/test_session_memory.py
git commit -m "feat(memory): add unified session_memory.json and tree inspection CLI"
```

---

### Task 3: Dynamic Prompt-Aware Policy Engine & Custom Mode Presets

**Files:**
- Modify: `server/odessus/models.py`
- Modify: `server/odessus/policy.py`
- Modify: `server/odessus/router.py`
- Modify: `tests/unit/test_policy.py`

**Interfaces:**
- Consumes: `models.py:TaskRequirements`, `models.py:ExecutionTier`, `models.py:IsolationMode`
- Produces:
  - `classify_prompt_requirements(prompt: str) -> TaskRequirements`: Extracts `OperationKind`, `Sensitivity`, and `NetworkAccess` from prompt.
  - `ExecutionPreset` enum: `AUTO_ROUTE`, `STAGE_PIPELINE`, `DOCKER_SANDBOX`, `CONTAINER_DOCKER`, `AIRGAPPED`, `TRUSTED_HOST`.
  - `decide_with_preset(preset: ExecutionPreset, requirements: TaskRequirements, profile: AgentCliProfile, ...) -> PolicyDecision`.

- [ ] **Step 1: Write failing test for prompt classification and custom execution presets**

In `tests/unit/test_policy.py`:
```python
def test_classify_prompt_requirements():
    from odessus.policy import classify_prompt_requirements
    req_read = classify_prompt_requirements("Review this code for potential memory leaks")
    self.assertEqual(req_read.operation_kind, OperationKind.READ_ONLY)
    self.assertEqual(req_read.network, NetworkAccess.NONE)
    
    req_net = classify_prompt_requirements("Download the requests library and run tests")
    self.assertEqual(req_net.operation_kind, OperationKind.EXECUTION)
    self.assertIn(req_net.network, (NetworkAccess.ALLOWLISTED, NetworkAccess.HOST_DEFAULT))

def test_decide_with_stage_pipeline_preset():
    from odessus.policy import decide_with_preset, ExecutionPreset
    # test preset routing
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --with pytest python -m pytest tests/unit/test_policy.py::PolicyTests::test_classify_prompt_requirements -v`  
Expected: FAIL with `ImportError: cannot import name 'classify_prompt_requirements'`

- [ ] **Step 3: Implement prompt classification and preset decision in `policy.py`**

- Add keyword and semantic pattern classification in `classify_prompt_requirements()`.
- Add `ExecutionPreset` and `decide_with_preset()` to support custom operator modes without rigid rejections.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --with pytest python -m pytest tests/unit/test_policy.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add server/odessus/models.py server/odessus/policy.py server/odessus/router.py tests/unit/test_policy.py
git commit -m "feat(policy): add prompt-aware requirements classification and execution presets"
```

---

### Task 4: Docker Sandboxes (`sbx`) Sandboxing & Execution Selection

**Files:**
- Modify: `server/odessus/docker_sandbox_executor.py`
- Modify: `server/odessus/agent_containers.py`
- Modify: `tests/unit/test_docker_sandbox_executor.py`

**Interfaces:**
- Consumes: `docker_sandbox_executor.py:sbx_doctor`, `DockerSandboxExecutor`
- Produces:
  - `DockerSandboxMode` enum: `DIRECT_MOUNT`, `CLONE`.
  - Truthful auth diagnostics in `sbx_doctor` (`sbx login required`).
  - Container fallback recommendation if sbx is unauthenticated.
  - Session and harness container labelling: `odessus.session=<id>`, `odessus.harness=<name>`.

- [ ] **Step 1: Write failing test for sbx execution modes and fallback diagnostics**

In `tests/unit/test_docker_sandbox_executor.py`:
```python
def test_sbx_unauthenticated_diagnostics():
    def mock_runner(cmd, timeout):
        return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="error: not signed in to Docker")
    report = sbx_doctor(runner=mock_runner)
    self.assertFalse(report.available)
    self.assertTrue(any("sbx login" in issue or "signed in" in issue for issue in report.issues))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --with pytest python -m pytest tests/unit/test_docker_sandbox_executor.py -k test_sbx_unauthenticated_diagnostics -v`  
Expected: FAIL

- [ ] **Step 3: Implement `DockerSandboxMode`, clear diagnostics, and session labelling**

Update `server/odessus/docker_sandbox_executor.py` to identify auth errors, support mount options, and apply labels.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --with pytest python -m pytest tests/unit/test_docker_sandbox_executor.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add server/odessus/docker_sandbox_executor.py server/odessus/agent_containers.py tests/unit/test_docker_sandbox_executor.py
git commit -m "feat(sandbox): enhance sbx sandboxing mode selection, diagnostics, and session labelling"
```

---

### Task 5: Consecutive Multi-Harness Pipeline Orchestrator & Workspace Fencing

**Files:**
- Modify: `server/odessus/control_plane.py`
- Modify: `server/odessus/stdio.py`
- Modify: `tests/unit/test_control_plane.py`
- Modify: `tests/unit/test_stdio.py`

**Interfaces:**
- Consumes: `merkle.py:MerkleTree`, `session_memory.py:SessionMemory`, `policy.py:decide_with_preset`
- Produces:
  - Single-writer workspace lock: `runtime.stage_lock`.
  - Sequential pipeline launcher: `launch_pipeline(session_id, stages: list[StageSpec])`.
  - In-session stage closing: `close_stage(session_id, stage_index)`.
  - Hash-chained stage transitions in `events.jsonl` and stage history persistence in `panes.json`.
  - stdio RPC methods: `session_launch_pipeline`, `session_stage_close`, `session_memory_get`.

- [ ] **Step 1: Write failing tests for consecutive stage execution and workspace fencing**

In `tests/unit/test_control_plane.py`:
```python
def test_consecutive_pipeline_execution():
    # Launches Stage 1 -> finishes -> launches Stage 2 in same workspace with updated session_memory.json
    ...
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --with pytest python -m pytest tests/unit/test_control_plane.py -k test_consecutive_pipeline_execution -v`  
Expected: FAIL

- [ ] **Step 3: Implement consecutive stage orchestration, fencing, and stdio RPCs**

Update `control_plane.py` and `stdio.py` to support `stage_lock`, sequential execution, Merkle checkpoints between stages, and stdio protocol methods.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --with pytest python -m pytest tests/unit/test_control_plane.py tests/unit/test_stdio.py -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add server/odessus/control_plane.py server/odessus/stdio.py tests/unit/test_control_plane.py tests/unit/test_stdio.py
git commit -m "feat(orchestrator): implement consecutive multi-harness pipeline and workspace fencing"
```

---

### Task 6: Native Apple-Aesthetic macOS UI Overhaul & Herdr Terminal Auto-Layout

**Files:**
- Modify: `odessus-app/Sources/OdessusApp/Theme.swift`
- Modify: `odessus-app/Sources/OdessusApp/Views.swift`
- Modify: `odessus-app/Sources/OdessusApp/Harness.swift`
- Modify: `odessus-app/Sources/OdessusApp/TerminalPane.swift`
- Modify: `odessus-app/Sources/OdessusApp/AppModel.swift`
- Modify: `odessus-app/Sources/OdessusApp/AppModel+Workspace.swift`
- Modify: `odessus-app/Tests/OdessusKitTests/TerminalFilterTests.swift`

**Interfaces:**
- Consumes: `OdessusKit.TerminalBridge`, `OdessusKit.ManagedSession`, `OdessusKit.Client`
- Produces:
  - `Theme`: Light / Dark / System mode toggle and dynamic semantic colors.
  - Antigravity Sidebar: Projects tree with collapsible folders, multi-session conversation rows, relative timestamps, search bar, and `+ New Conversation` button.
  - Herdr Dynamic Grid (`PaneGrid`): Auto-layout for 1, 2, 2×2, 3×2 panes with in-pane close buttons (`xmark`) and smooth reflow animation.
  - Stage History Replay: Tab strip allowing instant replay of closed stage transcripts and Merkle diffs.
  - Floating Prompt Composer: Antigravity-style pill row (Model picker, Mode picker, submit arrow).

- [ ] **Step 1: Write Swift unit test for grid auto-layout calculation and theme appearance**

In `odessus-app/Tests/OdessusKitTests/ActionTests.swift`:
```swift
func testGridDimensionsCalculation() {
    XCTAssertEqual(PaneGridDimensions.calculate(count: 1), GridDim(cols: 1, rows: 1))
    XCTAssertEqual(PaneGridDimensions.calculate(count: 2), GridDim(cols: 2, rows: 1))
    XCTAssertEqual(PaneGridDimensions.calculate(count: 3), GridDim(cols: 2, rows: 2))
    XCTAssertEqual(PaneGridDimensions.calculate(count: 4), GridDim(cols: 2, rows: 2))
    XCTAssertEqual(PaneGridDimensions.calculate(count: 5), GridDim(cols: 3, rows: 2))
}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd odessus-app && swift test`  
Expected: FAIL with `cannot find 'PaneGridDimensions' in scope`

- [ ] **Step 3: Implement Apple-aesthetic UI, Light/Dark mode, Antigravity sidebar, and Herdr grid layout**

- Update `Theme.swift` with Light/Dark appearance mode state and dynamic colors.
- Update `TerminalPane.swift` with `PaneGridDimensions`, in-pane close button, and smooth auto-reflow.
- Update `Views.swift` and `Harness.swift` with Antigravity-style sidebar (Projects -> Sessions tree) and floating composer.
- Update `AppModel.swift` to retain closed stage history and transcripts.

- [ ] **Step 4: Run test to verify it passes**

Run: `cd odessus-app && swift test`  
Expected: PASS

- [ ] **Step 5: Verify build with local script**

Run: `scripts/build-odessus-app.sh`  
Expected: Build passes, produces `dist/Odessus.app`.

- [ ] **Step 6: Commit**

```bash
git add odessus-app/
git commit -m "feat(ui): add Apple aesthetic theme, Antigravity sidebar, Herdr terminal grid, and light/dark mode"
```
