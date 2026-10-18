"""Keeps one worktree's view current in the index store.

``refresh`` rebuilds the view from git (cheap: clean files reuse blob ids),
returns immediately when the root is unchanged, and otherwise syncs only
unseen blobs and drops the superseded view unless it is pinned (for example
by a checkpoint). File watching (FSEvents) calls ``refresh``; this module has
no watcher of its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from odessus.index.embeddings import EmbeddingModel
from odessus.index.merkle import MerkleView, ViewDiff, build_view_from_worktree, diff_views
from odessus.index.store import IndexStore, LiteralHit, SyncReport, worktree_reader


@dataclass(frozen=True, slots=True)
class RefreshReport:
    root: str
    changed: bool
    diff: ViewDiff | None
    sync: SyncReport | None


@dataclass(frozen=True, slots=True)
class Readiness:
    lexical_ready: bool
    semantic_fraction: float

    @property
    def label(self) -> str:
        if not self.lexical_ready:
            return "not-indexed"
        if self.semantic_fraction >= 1.0:
            return "ready"
        return "lexical-only" if self.semantic_fraction == 0.0 else "semantic-partial"


class WorktreeIndexer:
    def __init__(
        self,
        store: IndexStore,
        worktree: Path,
        *,
        embedding_model: EmbeddingModel | None = None,
    ) -> None:
        self._store = store
        self._embedding_model = embedding_model
        self._worktree = worktree.resolve()
        self._view: MerkleView | None = None
        self._pinned: set[str] = set()

    @property
    def view(self) -> MerkleView | None:
        return self._view

    def pin(self, root: str) -> None:
        self._pinned.add(root)

    def unpin(self, root: str) -> None:
        self._pinned.discard(root)

    def refresh(self) -> RefreshReport:
        new_view = build_view_from_worktree(self._worktree)
        previous = self._view
        if previous is not None and previous.root == new_view.root:
            return RefreshReport(new_view.root, changed=False, diff=None, sync=None)

        sync = self._store.sync_view(new_view, worktree_reader(self._worktree))
        diff = diff_views(previous, new_view) if previous is not None else None
        self._view = new_view
        if previous is not None and previous.root not in self._pinned:
            self._store.drop_view(previous.root)
        return RefreshReport(new_view.root, changed=True, diff=diff, sync=sync)

    def readiness(self) -> Readiness:
        indexed = self._view is not None and self._store.has_view(self._view.root)
        if not indexed or self._embedding_model is None:
            return Readiness(lexical_ready=indexed, semantic_fraction=0.0)
        return Readiness(
            lexical_ready=True,
            semantic_fraction=self._store.semantic_coverage(self._view.root, self._embedding_model),
        )

    def search_literal(self, needle: str, *, limit: int = 100) -> list[LiteralHit]:
        if self._view is None:
            raise RuntimeError("worktree has not been indexed yet; call refresh() first")
        return self._store.search_literal(self._view.root, needle, limit=limit)
