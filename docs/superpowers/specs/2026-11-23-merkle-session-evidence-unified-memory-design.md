# Merkle Session Evidence, Unified Memory, Consecutive Pipelines, Policy Engine, and Apple-Aesthetic UI

**Date:** 2026-11-23  
**Status:** Approved design  
**Parents:** `2026-11-13-sandboxes-indexing-pr-aware-supervision-design.md`, `2026-09-16-local-docker-allowlisted-egress-design.md`  
**Plan:** `../plans/2026-11-23-merkle-session-evidence-unified-memory-plan.md`

---

## 1. Goal

1. **Connect Harnesses via Merkle Session Evidence**: Make the SHA-256 Merkle tree the live state spine connecting all agent harnesses. Any model running in the session can trace back errors directly to exact modified subtrees, files, and line-chunks before investigating.
2. **Unified Memory Across Harnesses**: Maintain a live, structured `.odessus/session_memory.json` in the workspace root. Any CLI model picks up context, goals, previous stage outputs, and error provenance directly from disk without manual prompt dumping or token-heavy handoffs.
3. **Consecutive Execution in Singular Sessions**: Execute multi-harness pipelines (e.g., Plan [Claude] → Code [Codex] → Verify [OpenCode]) consecutively within a singular session ID, protected by single-writer workspace fencing to eliminate work overlapping and file race conditions.
4. **Continuously Improving & Memory-Optimal Merkle Tree**: Implement incremental subtree hashing (descending only into changed paths), line-bounded content chunk deduplication, and sparse diff DAG retention to bound memory usage while preserving full cryptographic verification.
5. **Dynamic Prompt-Based Policy Engine & Custom Needs**:
   - Synthesize security policies and task requirements directly from prompt intent and requested work.
   - Intelligently select and configure the required harness and isolation level (`docker_sandbox`, `docker`, or `trusted_host`).
   - Fix policy engine friction: eliminate unnecessary blockages, allow custom operator overrides, support custom mode presets, and synthesize fine-grained egress rules.
6. **Docker Sandboxes (`sbx`) Execution Selection**:
   - Provide explicit runner configuration for Docker Sandboxes (`sbx` microVM): direct-mount vs clone, session labelling (`odessus.session=<id>`), truthful diagnostics when unauthenticated, and clean fallback to container isolation.
7. **Apple-Aesthetic UI Overhaul (Antigravity-Style)**:
   - Sidebar hierarchy: Collapsible Projects tree with multi-session conversations, search, pinned conversations, relative timestamps, and active status indicators.
   - Embedded Herdr-style terminal grid: Dynamic auto-layout (1, 2, 2×2, 3×2) with per-pane live status indicators, harness headers, and in-pane close (`xmark`) buttons with smooth auto-reflow animation.
   - Closed terminal & stage history retention: Persist and replay transcripts and Merkle diffs by `(session_id, stage_index, profile_id)` even after the terminal process exits.
   - Floating prompt composer with pill menus, model picker, custom mode selector, and Light/Dark mode toggle.

---

## 2. System Architecture

```text
                                  +---------------------------------------+
                                  |     Odessus macOS App (SwiftUI)       |
                                  |  - Antigravity Sidebar & Projects     |
                                  |  - Herdr Dynamic Terminal Grid        |
                                  |  - Stage History Replay Tabs          |
                                  |  - Light / Dark Mode & Custom Modes   |
                                  +-------------------+-------------------+
                                                      |
                                             JSON-RPC / stdio
                                                      |
                                                      v
                                  +---------------------------------------+
                                  |        Odessus Control Plane          |
                                  |  - Prompt-Aware Policy Engine         |
                                  |  - Single-Writer Workspace Fencer     |
                                  |  - Consecutive Stage Orchestrator     |
                                  |  - Execution Backend Selector         |
                                  |      * sbx (microVM)                  |
                                  |      * docker (container egress)      |
                                  |      * trusted_host                   |
                                  +-------------------+-------------------+
                                                      |
                           +--------------------------+--------------------------+
                           |                                                     |
                           v                                                     v
              +--------------------------+                         +--------------------------+
              |    Workspace Sandbox     |                         |  Incremental Merkle DAG  |
              |  - .odessus/             |                         |  - Delta Subtree Hashing |
              |      session_memory.json | <---------------------> |  - Chunk Deduplication   |
              |  - Shared working copy   |     Syncs Root & Diff   |  - Error Provenance      |
              |  - Isolated single-writer|                         |  - Rollback Engine       |
              +--------------------------+                         +--------------------------+
                           ^
                           | Sequential Fenced Turns
            +--------------+--------------+
            |              |              |
     [Stage 1: Claude]   [Stage 2: Codex]  [Stage 3: Verify]
```

---

## 3. Detailed Component Specifications

### 3.1. Incremental Merkle Engine (`merkle.py`)

* **Incremental Subtree Re-Hashing**:
  * Instead of re-scanning the entire workspace directory on every turn, `MerkleTree.update(workspace_root)` compares directory `mtime` and descendant markers, descending only into modified subtrees.
  * Preserves domain separation: file leaf (`F\0`), symlink (`L\0`), directory (`D\0`).
* **Content-Addressed Chunk Cache**:
  * Files are segmented into line-bounded chunks via `chunk_text()`.
  * Chunks are stored in a session-level hash cache keyed by `digest`. If an edit modifies 5 lines in a 1,000-line file, only the affected chunk is re-hashed; all other chunk hashes are reused.
* **Sparse Diff DAG & Memory Bounding**:
  * Intermediate checkpoints are retained as diff nodes:
    $$\text{Checkpoint}_k = (\text{Root}_k, \Delta_{k-1 \to k}, \text{ErrorAnnotation}_k)$$
  * Full tree directory structures are pruned from memory after diff computation, retaining only root hashes and sparse path changes. Memory scales with active file changes ($O(\Delta)$), not total repository size ($O(N)$).

### 3.2. Unified Session Memory (`.odessus/session_memory.json`)

* The control plane writes and refreshes `.odessus/session_memory.json` at every stage boundary.
* **Exclusion Guarantee**: `.odessus/` is permanently excluded from change evidence, git status, and PR diffs, preventing self-referential dirty states.
* **Memory Schema**:
  ```json
  {
    "version": 1,
    "session_id": "uuid-string",
    "project": "Odessus",
    "objective": "High-level goal of the session",
    "merkle_root": "64-char-sha256-hash",
    "active_stage": {
      "index": 2,
      "profile_name": "codex",
      "status": "running"
    },
    "stage_history": [
      {
        "index": 1,
        "profile_name": "claude",
        "status": "completed",
        "exit_code": 0,
        "root_before": "hash0...",
        "root_after": "hash1...",
        "modified_paths": ["server/odessus/auth.py"]
      }
    ],
    "cumulative_diff": {
      "added": [],
      "modified": ["server/odessus/auth.py"],
      "removed": []
    },
    "error_provenance": {
      "has_error": true,
      "failed_stage": 1,
      "culprit_paths": ["server/odessus/auth.py"],
      "culprit_chunk_hashes": ["8f14b2..."],
      "error_excerpt": "SyntaxError: invalid syntax at line 42",
      "exit_code": 1
    }
  }
  ```
* **Zero Prompt-Context Overhead**: Models entering subsequent stages read `.odessus/session_memory.json` directly from the filesystem. They immediately know:
  1. What previous stages accomplished.
  2. The exact files that changed.
  3. Any compile/test errors and their exact file/chunk locations.

### 3.3. Error Provenance & Tree Backtracking

* **Root-to-Leaf Provenance**:
  * When a stage exits with non-zero status or fails automated verification (test/compiler/linter), the control plane flags the stage's Merkle delta with an `ErrorRecord`.
  * The error record pins the error text to the specific diff paths and chunk hashes modified in that turn.
* **CLI & Tool Commands**:
  * `odessus tree trace-error`: Inspects the active session's Merkle DAG, outputting the exact harness, commit/diff node, file paths, and line chunks where the error was introduced.
  * `odessus tree rollback <root_hash> [relative_path]`: Reverts either a specific file or an entire subtree to a previous checkpoint's cryptographic state, allowing a subsequent harness to start clean from the last known good state.

### 3.4. Consecutive Multi-Harness Execution & Workspace Fencing

* **Single-Writer Lock**:
  * A session maintains an internal `threading.RLock` and `active_stage_lock`.
  * Only one harness process (PTY or headless) can hold write access to `workspace` at any given time.
* **Stage Pipeline Transition Lifecycle**:
  ```text
  [Operator / Pipeline Request]
                |
                v
  Stage 1: Acquire Lock -> Start PTY -> Stream Output -> Exit / Yield
                |
                v
  Checkpoint: Compute Merkle Delta -> Update .odessus/session_memory.json -> Log events.jsonl
                |
                v
  Stage 2: Acquire Lock -> Start PTY -> Read session_memory.json -> Work directly
  ```
* **In-Session Termination & Manual Close**:
  * If the user clicks close on a stage in the UI, `control_plane.close_stage(session_id, stage_id)` gracefully terminates the stage process (SIGHUP/SIGTERM), saves its output, computes the delta, updates unified memory, and unblocks the pipeline.

### 3.5. Dynamic Prompt-Aware Policy Engine & Custom Needs

* **Prompt & Work Analysis (`policy.py` & `router.py`)**:
  * Automatically parses prompt semantics to classify work requirements:
    * **Operation Kind**: `READ_ONLY` (code review, investigation), `WORKSPACE_EDIT` (bugfix, refactor), `EXECUTION` (running tests, build scripts), or `NETWORK_SYNC` (package downloads, git).
    * **Sensitivity & Network Requirements**: Distinguishes airgapped local tasks from tasks requiring provider API access or package downloads.
  * Generates an actionable `TaskRequirements` structure directly from the prompt, avoiding false blockages.
* **Policy Engine Overhaul**:
  * Replaces rigid binary rejections with adaptive policy resolution:
    * If network is requested, synthesizes an allowlist or routes to allowlisted container egress rather than blanket blocking.
    * If high-risk or external tools are requested, prompts for a specific 1-click authorization rather than silently terminating.
* **Custom Operator Modes & Harness Focusing**:
  * **Harness Focusing**: Users can explicitly pin a specific harness (e.g. Focus on Claude, Focus on Codex, or Focus on OpenCode) or configure a custom stage sequence.
  * **Custom Mode Presets**:
    1. `Auto-Route` (Default): Policy engine chooses the best harness and isolation level based on the prompt.
    2. `Stage Pipeline`: Automatically chains Plan → Code → Verify harnesses.
    3. `Isolated MicroVM` (`docker_sandbox` sbx): Runs inside an isolated microVM with host-brokered credential injection.
    4. `Container Sandbox` (`docker` egress allowlist): Runs inside an egress-filtered container.
    5. `Airgapped Hermetic`: No network access, ephemeral workspace copy.
    6. `Interactive Terminal`: Direct developer control with live PTY.

### 3.6. Docker Sandboxes (`sbx`) Sandboxing & Execution Selection

* **Execution Modes**:
  * **Direct Mount**: Mounts the disposable per-session workspace directly into the `sbx` microVM (`--mount`).
  * **Clone Mode**: Clones the workspace into the microVM's local storage for maximum host isolation.
* **Truthful Status & Diagnostics**:
  * When `sbx` is unauthenticated or Docker daemon is unreachable, the doctor clearly reports the actionable status (`sbx login required` or `Docker desktop/OrbStack offline`) and provides an automatic fallback to proven container isolation (`docker`) with the user's consent.
* **Session Tracking**:
  * Every created sandbox container/microVM is labelled `odessus.session=<id>` and `odessus.harness=<name>`, ensuring that session cancellation or termination leaves zero orphaned VMs or network interfaces.

### 3.7. Native Apple-Aesthetic UI Overhaul

* **Appearance & Theme System (`Theme.swift`)**:
  * Dedicated **Light Mode**, **Dark Mode**, and **System Sync** toggle in header and settings.
  * Semantic macOS system colors (`NSColor.controlBackgroundColor`, `NSColor.windowBackgroundColor`, `NSColor.separatorColor`).
  * Translucent sidebar and window header with `.background(.ultraThinMaterial)`.
* **Sidebar Hierarchy (Antigravity-Style)**:
  * Top bar: Traffic lights inset, Back/Forward navigation, Search bar, and `+ New Conversation` pill button.
  * Secondary items: Automations, Customizations, Pinned Conversations.
  * **Projects & Multi-Session Tree**:
    * Collapsible project disclosure groups (e.g., `Odessus`, `Pocket Tutor Web`).
    * Under each project: active and past conversation sessions showing title, relative time (`now`, `10m ago`), activity indicator dot, and hover context menu (Pin, Rename, Close).
* **Embedded Herdr-Style Terminal Grid (`TerminalPane.swift`)**:
  * **Dynamic Responsive Tiling**:
    * 1 pane: Full container width/height.
    * 2 panes: 50/50 side-by-side or stacked vertically based on window ratio.
    * 3–4 panes: Balanced 2×2 grid.
    * 5–6 panes: Balanced 3×2 grid.
  * **Header Controls**:
    * Live status dot (pulsing green = working, orange = waiting, gray = done).
    * Harness label (e.g. `Claude (Stage 1)`).
    * Close button (`xmark` icon): Closes the active PTY via `closeAgent()`, saving output and smoothly reflowing the grid via `withAnimation(Motion.snappy)`.
* **Closed Stage Replay & Conversation History**:
  * Finished or closed stages remain accessible in a top "Stage History" strip.
  * Clicking a past stage switches the terminal view to replay mode, reading from `terminal-<stage>.txt` with the associated Merkle diff in the inspector.
* **Floating Antigravity-Style Prompt Composer**:
  * Floating rounded container with subtle border (`Color.primary.opacity(0.08)`) and soft shadow.
  * Bottom pill bar: `+` action button, Model/Harness selection pill (`Claude 3.7 Sonnet ∨`), Mode pill (`Auto-Route ∨`, `Stage Pipeline ∨`, `sbx MicroVM ∨`), Light/Dark appearance toggle, and circular submit button.

---

## 4. Error Handling & Edge Cases

| Scenario | Handling Strategy |
| --- | --- |
| Harness crashes abruptly (SIGKILL/OOM) | Control plane detects non-zero exit; computes Merkle diff of whatever was written; logs crash event in `events.jsonl`; populates `error_provenance` in `.odessus/session_memory.json` so the next harness can recover or roll back. |
| Model attempts concurrent file writes | Prevented by single-writer lock; consecutive stages wait until the active harness yields or exits. |
| `sbx` unauthenticated or fails | Doctor detects auth state; policy engine explains reason with fix command (`sbx login`) and offers proven container fallback. |
| Prompt requests unallowlisted network | Policy engine analyzes prompt domains, generates targeted allowlist proposal, or routes to interactive approval rather than silent failure. |
| Large repository indexing overhead | Subtree hashing descends only into modified folders; chunk cache memoizes unchanged line blocks; directory hashes avoid full scans. |
| Dirty workspace on session start | Baseline Merkle tree captures dirty state at launch; `session_memory.json` tracks cumulative deltas relative to baseline. |
| Secret file exposure | Secret-named files (`.env`, `*.pem`, `id_rsa`) are never copied into the workspace, never tracked in `.odessus/session_memory.json`, and filtered from change evidence. |

---

## 5. Testing & Verification Plan

1. **Incremental Merkle Engine Tests (`test_merkle.py`)**:
   - Verify incremental subtree update produces identical root hash to full build.
   - Verify chunk cache hits on unchanged files.
   - Verify `trace_error()` correctly identifies culprit paths and chunks.
   - Verify `rollback()` restores modified files to the specified checkpoint root hash.
2. **Consecutive Pipeline & Fencing Tests (`test_control_plane.py`)**:
   - Launch multi-stage session; verify single-writer lock blocks simultaneous writes.
   - Verify Stage 1 completion triggers Stage 2 start in the same workspace.
   - Verify `.odessus/session_memory.json` contains valid JSON and updates at each transition.
   - Verify evidence verification (`odessus evidence verify`) passes on chained multi-stage events.
3. **Policy Engine & Docker Sandboxes Tests (`test_policy.py`, `test_docker_sandbox.py`)**:
   - Test prompt-derived task requirements generation and mode mapping.
   - Test `sbx` execution selection, label propagation, and error fallback.
4. **Swift App UI Tests (`OdessusKitTests`)**:
   - Test terminal grid auto-layout calculation (1, 2, 3, 4, 5 panes).
   - Test terminal close action triggers smooth reflow.
   - Test Light / Dark mode toggle updates theme tokens.
   - Test session history replay for closed stages.
