"""Unified session memory and workspace state management.

Maintains .odessus/session_memory.json in the workspace root at stage boundaries.
Ensures .odessus/ is permanently excluded from change evidence, git status, and PR diffs.
Provides cryptographic provenance, stage history tracking, and tree snapshot persistence.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from odessus.merkle import (
    DEFAULT_EXCLUDED_DIRECTORIES,
    ErrorRecord,
    MerkleTree,
    TreeDiff,
    _cache_get,
    _cache_put,
    _is_secret_name,
)

SESSION_MEMORY_FILE = "session_memory.json"
ODESSUS_DIR_NAME = ".odessus"
_SAFE_ID_RE = re.compile(r"[0-9a-fA-F_-]{1,128}")

ODESSUS_HARNESS_SKILL_MD = """---
name: odessus-merkle-harness
description: Mandatory Odessus multi-terminal Merkle Memory & change completion protocol for AGY, Claude, Gemini, Codex, OpenCode, and Pi agents.
---

# Odessus Shared Merkle Memory & Multi-Terminal Herder Protocol

You are operating inside an **Odessus Managed Workspace** connected to a live cryptographic **Merkle Tree** and shared **Multi-Terminal Herder Bus**. Multiple agent terminals (e.g. Claude, Gemini, AGY, Codex) may be collaborating concurrently in this workspace.

## Mandatory Rules for Every Task & Edit

1. **Inspect Shared State First**:
   - Before making changes or diagnosing bugs, check `.odessus/session_memory.json`.
   - It contains the current `merkle_root`, `objective`, `cumulative_diff` (`added`, `modified`, `removed`), `stage_history` across all terminals, and `error_provenance` (`culprit_paths`, `culprit_chunk_hashes`, `error_excerpt`).
2. **Coordinate Across Terminals**:
   - All terminals in this session share this working copy and the same Merkle tree.
   - Check `cumulative_diff` in `.odessus/session_memory.json` so you do not overwrite another terminal's in-progress fixes.
3. **Complete & Verify Every Change**:
   - After modifying any file, verify your changes compile/pass tests and ensure all edits are saved cleanly inside the workspace root (never modify files outside the workspace).
   - Summarize the exact files added, modified, or removed at the end of your turn so Odessus can checkpoint the Merkle root and update `changes.json` and `session_memory.json`.
"""


def install_workspace_harness_skill(workspace_root: Path) -> Path:
    """Install the Odessus Merkle Harness skill into .odessus/skills/ inside the workspace."""
    skill_dir = workspace_root / ODESSUS_DIR_NAME / "skills" / "odessus-merkle-harness"
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_file = skill_dir / "SKILL.md"
    if not skill_file.exists():
        skill_file.write_text(ODESSUS_HARNESS_SKILL_MD, encoding="utf-8")
    return skill_file


def _validate_safe_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


@dataclass
class StageRecord:
    index: int
    profile_name: str
    status: str
    exit_code: int = 0
    root_before: str = ""
    root_after: str = ""
    modified_paths: tuple[str, ...] = ()
    harness_session_id: str = ""
    pane_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "profile_name": self.profile_name,
            "status": self.status,
            "exit_code": self.exit_code,
            "root_before": self.root_before,
            "root_after": self.root_after,
            "modified_paths": list(self.modified_paths),
            "harness_session_id": self.harness_session_id,
            "pane_id": self.pane_id,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StageRecord":
        return cls(
            index=int(data["index"]),
            profile_name=str(data["profile_name"]),
            status=str(data["status"]),
            exit_code=int(data.get("exit_code", 0)),
            root_before=str(data.get("root_before", "")),
            root_after=str(data.get("root_after", "")),
            modified_paths=tuple(data.get("modified_paths", ())),
            harness_session_id=str(data.get("harness_session_id", "")),
            pane_id=str(data.get("pane_id", "")),
        )


@dataclass
class ErrorProvenance:
    has_error: bool = False
    failed_stage: int | None = None
    culprit_paths: tuple[str, ...] = ()
    culprit_chunk_hashes: tuple[str, ...] = ()
    error_excerpt: str = ""
    exit_code: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "has_error": self.has_error,
            "failed_stage": self.failed_stage,
            "culprit_paths": list(self.culprit_paths),
            "culprit_chunk_hashes": list(self.culprit_chunk_hashes),
            "error_excerpt": self.error_excerpt,
            "exit_code": self.exit_code,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ErrorProvenance":
        if not data:
            return cls()
        return cls(
            has_error=bool(data.get("has_error", False)),
            failed_stage=data.get("failed_stage"),
            culprit_paths=tuple(data.get("culprit_paths", ())),
            culprit_chunk_hashes=tuple(data.get("culprit_chunk_hashes", ())),
            error_excerpt=str(data.get("error_excerpt", "")),
            exit_code=int(data.get("exit_code", 0)),
        )

    @classmethod
    def from_error_record(cls, record: ErrorRecord) -> "ErrorProvenance":
        return cls(
            has_error=True,
            failed_stage=record.failed_stage,
            culprit_paths=tuple(record.culprit_paths),
            culprit_chunk_hashes=tuple(record.culprit_chunks),
            error_excerpt=record.error_excerpt,
            exit_code=record.exit_code,
        )


@dataclass
class SessionMemory:
    session_id: str
    objective: str = ""
    merkle_root: str = ""
    active_stage: dict[str, Any] | None = None
    stage_history: list[StageRecord] = field(default_factory=list)
    cumulative_diff: dict[str, list[str]] = field(
        default_factory=lambda: {"added": [], "modified": [], "removed": []}
    )
    error_provenance: ErrorProvenance = field(default_factory=ErrorProvenance)
    project: str = "Odessus"
    version: int = 1

    def __post_init__(self) -> None:
        if self.error_provenance is None:
            self.error_provenance = ErrorProvenance()
        elif isinstance(self.error_provenance, dict):
            self.error_provenance = ErrorProvenance.from_dict(self.error_provenance)
        if self.stage_history:
            self.stage_history = [
                s if isinstance(s, StageRecord) else StageRecord.from_dict(s)
                for s in self.stage_history
            ]
        if not isinstance(self.cumulative_diff, dict):
            self.cumulative_diff = {"added": [], "modified": [], "removed": []}
        else:
            self.cumulative_diff = {
                "added": list(self.cumulative_diff.get("added", [])),
                "modified": list(self.cumulative_diff.get("modified", [])),
                "removed": list(self.cumulative_diff.get("removed", [])),
            }

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "session_id": self.session_id,
            "project": self.project,
            "objective": self.objective,
            "merkle_root": self.merkle_root,
            "active_stage": self.active_stage,
            "stage_history": [s.to_dict() for s in self.stage_history],
            "cumulative_diff": {
                "added": list(self.cumulative_diff.get("added", [])),
                "modified": list(self.cumulative_diff.get("modified", [])),
                "removed": list(self.cumulative_diff.get("removed", [])),
            },
            "error_provenance": self.error_provenance.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionMemory":
        return cls(
            version=data.get("version", 1),
            session_id=data.get("session_id", ""),
            project=data.get("project", "Odessus"),
            objective=data.get("objective", ""),
            merkle_root=data.get("merkle_root", ""),
            active_stage=data.get("active_stage"),
            stage_history=[
                StageRecord.from_dict(s) if isinstance(s, dict) else s
                for s in data.get("stage_history", [])
            ],
            cumulative_diff=data.get(
                "cumulative_diff", {"added": [], "modified": [], "removed": []}
            ),
            error_provenance=ErrorProvenance.from_dict(data.get("error_provenance")),
        )

    def save(self, workspace_root: Path, tree: MerkleTree | None = None) -> Path:
        odessus_dir = workspace_root / ODESSUS_DIR_NAME
        odessus_dir.mkdir(parents=True, exist_ok=True)
        memory_file = odessus_dir / SESSION_MEMORY_FILE

        if tree is not None:
            save_tree_snapshot(workspace_root, tree)
            self.merkle_root = tree.root_hash

        temp_file = odessus_dir / f"session_memory.{uuid.uuid4().hex}.tmp"
        with temp_file.open("w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2)
            f.write("\n")
        temp_file.replace(memory_file)
        return memory_file

    @classmethod
    def load(cls, workspace_root: Path) -> "SessionMemory" | None:
        memory_file = workspace_root / ODESSUS_DIR_NAME / SESSION_MEMORY_FILE
        if not memory_file.exists():
            return None
        try:
            with memory_file.open("r", encoding="utf-8") as f:
                data = json.load(f)
            return cls.from_dict(data)
        except (json.JSONDecodeError, OSError):
            return None

    def record_error(self, error: ErrorRecord | ErrorProvenance) -> None:
        if isinstance(error, ErrorRecord):
            self.error_provenance = ErrorProvenance.from_error_record(error)
        else:
            self.error_provenance = error

    def clear_error(self) -> None:
        self.error_provenance = ErrorProvenance(has_error=False)

    def record_stage_completion(
        self,
        stage: StageRecord,
        new_merkle_root: str,
        diff: TreeDiff | None = None,
    ) -> None:
        self.stage_history.append(stage)
        self.merkle_root = new_merkle_root
        self.active_stage = None
        if diff is not None:
            prev_added = set(self.cumulative_diff.get("added", []))
            prev_modified = set(self.cumulative_diff.get("modified", []))
            prev_removed = set(self.cumulative_diff.get("removed", []))
            d_added, d_modified, d_removed = (
                set(diff.added),
                set(diff.modified),
                set(diff.removed),
            )
            new_added = (prev_added | (d_added - prev_removed)) - d_removed
            new_removed = (prev_removed | (d_removed - prev_added)) - d_added
            new_modified = (
                (prev_modified | d_modified | (prev_removed & d_added)) - new_added
            ) - new_removed
            self.cumulative_diff = {
                "added": sorted(new_added),
                "modified": sorted(new_modified),
                "removed": sorted(new_removed),
            }

    def update_cumulative_diff_from_trees(
        self, baseline: MerkleTree, current: MerkleTree
    ) -> None:
        diff = baseline.diff(current)
        self.cumulative_diff = {
            "added": list(diff.added),
            "modified": list(diff.modified),
            "removed": list(diff.removed),
        }


def save_tree_snapshot(workspace_root: Path, tree: MerkleTree) -> Path:
    root_hash = _validate_safe_id(tree.root_hash, "root_hash")
    odessus_dir = workspace_root / ODESSUS_DIR_NAME
    trees_dir = odessus_dir / "trees"
    chunks_dir = odessus_dir / "chunks"
    trees_dir.mkdir(parents=True, exist_ok=True)
    chunks_dir.mkdir(parents=True, exist_ok=True)
    trees_resolved = trees_dir.resolve()
    chunks_resolved = chunks_dir.resolve()

    for rel_path, chunk_tuple in tree._file_chunks.items():
        if _is_secret_name(Path(rel_path).name):
            continue
        for digest in chunk_tuple:
            safe_digest = _validate_safe_id(digest, "chunk digest")
            chunk_text_val = _cache_get(safe_digest)
            if chunk_text_val is not None:
                chunk_file = chunks_dir / safe_digest
                if chunk_file.resolve().parent != chunks_resolved:
                    raise ValueError(f"chunk path escapes store: {safe_digest}")
                if not chunk_file.exists():
                    chunk_file.write_text(
                        chunk_text_val,
                        encoding="utf-8",
                        errors="surrogateescape",
                    )

    tree_path = trees_dir / f"{root_hash}.json"
    if tree_path.resolve().parent != trees_resolved:
        raise ValueError(f"tree path escapes store: {root_hash}")
    temp_file = trees_dir / f"{root_hash}.{uuid.uuid4().hex}.tmp"
    with temp_file.open("w", encoding="utf-8") as f:
        json.dump(tree.to_dict(), f, indent=2)
        f.write("\n")
    temp_file.replace(tree_path)
    return tree_path


def load_tree_snapshot(workspace_root: Path, root_hash: str) -> MerkleTree | None:
    try:
        safe_root = _validate_safe_id(root_hash, "root_hash")
    except ValueError:
        return None
    odessus_dir = workspace_root / ODESSUS_DIR_NAME
    trees_dir = odessus_dir / "trees"
    tree_path = trees_dir / f"{safe_root}.json"
    if not tree_path.exists():
        return None
    if tree_path.resolve().parent != trees_dir.resolve():
        return None
    try:
        with tree_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        tree = MerkleTree.from_dict(data, root_path=workspace_root)

        chunks_dir = odessus_dir / "chunks"
        if chunks_dir.exists():
            chunks_resolved = chunks_dir.resolve()
            for chunk_tuple in tree._file_chunks.values():
                for digest in chunk_tuple:
                    try:
                        safe_digest = _validate_safe_id(digest, "chunk digest")
                    except ValueError:
                        continue
                    if _cache_get(safe_digest) is None:
                        chunk_file = chunks_dir / safe_digest
                        if (
                            chunk_file.exists()
                            and chunk_file.resolve().parent == chunks_resolved
                        ):
                            try:
                                _cache_put(
                                    safe_digest,
                                    chunk_file.read_text(
                                        encoding="utf-8", errors="surrogateescape"
                                    ),
                                )
                            except OSError:
                                pass
        return tree
    except (json.JSONDecodeError, OSError):
        return None
