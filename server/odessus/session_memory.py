"""Unified session memory and workspace state management.

Maintains .odessus/session_memory.json in the workspace root at stage boundaries.
Ensures .odessus/ is permanently excluded from change evidence, git status, and PR diffs.
Provides cryptographic provenance, stage history tracking, and tree snapshot persistence.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from odessus.merkle import (
    DEFAULT_EXCLUDED_DIRECTORIES,
    ErrorRecord,
    MerkleTree,
    TreeDiff,
    _CHUNK_STORE,
)

SESSION_MEMORY_FILE = "session_memory.json"
ODESSUS_DIR_NAME = ".odessus"


@dataclass
class StageRecord:
    index: int
    profile_name: str
    status: str
    exit_code: int = 0
    root_before: str = ""
    root_after: str = ""
    modified_paths: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "profile_name": self.profile_name,
            "status": self.status,
            "exit_code": self.exit_code,
            "root_before": self.root_before,
            "root_after": self.root_after,
            "modified_paths": list(self.modified_paths),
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
            self.cumulative_diff = {
                "added": sorted(
                    (set(self.cumulative_diff["added"]) | set(diff.added)) - set(diff.removed)
                ),
                "modified": sorted(
                    (set(self.cumulative_diff["modified"]) | set(diff.modified)) - set(diff.removed)
                ),
                "removed": sorted(
                    (set(self.cumulative_diff["removed"]) | set(diff.removed)) - set(diff.added)
                ),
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
    odessus_dir = workspace_root / ODESSUS_DIR_NAME
    trees_dir = odessus_dir / "trees"
    chunks_dir = odessus_dir / "chunks"
    trees_dir.mkdir(parents=True, exist_ok=True)
    chunks_dir.mkdir(parents=True, exist_ok=True)

    for chunk_tuple in tree._file_chunks.values():
        for digest in chunk_tuple:
            if digest in _CHUNK_STORE:
                chunk_file = chunks_dir / digest
                if not chunk_file.exists():
                    chunk_file.write_text(
                        _CHUNK_STORE[digest],
                        encoding="utf-8",
                        errors="surrogateescape",
                    )

    tree_path = trees_dir / f"{tree.root_hash}.json"
    temp_file = trees_dir / f"{tree.root_hash}.{uuid.uuid4().hex}.tmp"
    with temp_file.open("w", encoding="utf-8") as f:
        json.dump(tree.to_dict(), f, indent=2)
        f.write("\n")
    temp_file.replace(tree_path)
    return tree_path


def load_tree_snapshot(workspace_root: Path, root_hash: str) -> MerkleTree | None:
    odessus_dir = workspace_root / ODESSUS_DIR_NAME
    tree_path = odessus_dir / "trees" / f"{root_hash}.json"
    if not tree_path.exists():
        return None
    try:
        with tree_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        tree = MerkleTree.from_dict(data, root_path=workspace_root)

        chunks_dir = odessus_dir / "chunks"
        if chunks_dir.exists():
            for chunk_tuple in tree._file_chunks.values():
                for digest in chunk_tuple:
                    if digest not in _CHUNK_STORE:
                        chunk_file = chunks_dir / digest
                        if chunk_file.exists():
                            try:
                                _CHUNK_STORE[digest] = chunk_file.read_text(
                                    encoding="utf-8", errors="surrogateescape"
                                )
                            except OSError:
                                pass
        return tree
    except (json.JSONDecodeError, OSError):
        return None
