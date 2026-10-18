"""Merkle views of a repository state, built from git blob ids.

A view's leaves are ``(path, blob id)`` pairs. Clean tracked files reuse the
blob id git already stores, so building a view for a commit, a fresh worktree,
or a checkpoint costs no file hashing. Only dirty and untracked files are
hashed. A directory's hash covers its sorted children; the view root also
covers the exclusion rules, so changing them yields a different view.

Git runs with hooks and fsmonitor disabled and without optional index locks,
and dirty files are hashed in-process, so no repository-supplied code runs.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Mapping

from odessus.index.exclusions import IGNORE_FILE_NAME, IgnoreRules, is_secret_path


VIEW_FORMAT = "odessus-view-v1"
SIMHASH_BITS = 128
_GITLINK_MODE = "160000"
_SYMLINK_MODE = "120000"


class MerkleError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class MerkleView:
    root: str
    rules_digest: str
    leaves: Mapping[str, str]
    directories: Mapping[str, str]
    children: Mapping[str, tuple[tuple[str, str], ...]] = field(repr=False)

    @classmethod
    def from_leaves(
        cls,
        leaves: Mapping[str, str],
        *,
        rules_digest: str = IgnoreRules().digest,
    ) -> MerkleView:
        leaves = dict(sorted(leaves.items()))
        children: dict[str, dict[str, str]] = {"": {}}
        for path in leaves:
            parent = ""
            parts = path.split("/")
            for depth, name in enumerate(parts):
                is_leaf = depth == len(parts) - 1
                children.setdefault(parent, {})[name] = "b" if is_leaf else "t"
                if not is_leaf:
                    parent = f"{parent}/{name}" if parent else name
                    children.setdefault(parent, {})

        directories: dict[str, str] = {}

        def hash_directory(directory: str) -> str:
            lines = []
            for name, kind in sorted(children[directory].items()):
                child = f"{directory}/{name}" if directory else name
                child_hash = leaves[child] if kind == "b" else hash_directory(child)
                lines.append(f"{kind} {name}\0{child_hash}\n")
            digest = hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()
            directories[directory] = digest
            return digest

        tree_hash = hash_directory("")
        root = hashlib.sha256(
            f"{VIEW_FORMAT}\0{tree_hash}\0{rules_digest}".encode("utf-8")
        ).hexdigest()
        return cls(
            root=root,
            rules_digest=rules_digest,
            leaves=leaves,
            directories=directories,
            children={
                directory: tuple(sorted(entries.items()))
                for directory, entries in children.items()
            },
        )


@dataclass(frozen=True, slots=True)
class ViewDiff:
    added: tuple[str, ...]
    removed: tuple[str, ...]
    changed: tuple[str, ...]
    visited_paths: frozenset[str]

    @property
    def nodes_visited(self) -> int:
        return len(self.visited_paths)


def git_blob_id(content: bytes) -> str:
    """The id git assigns to ``content`` as a blob, without running git."""
    header = f"blob {len(content)}\0".encode("ascii")
    return hashlib.sha1(header + content, usedforsecurity=False).hexdigest()


def _git(repo: Path, *args: str) -> bytes:
    command = [
        "git",
        "--no-optional-locks",
        "-c", "core.hooksPath=/dev/null",
        "-c", "core.fsmonitor=false",
        "-C", str(repo),
        *args,
    ]
    try:
        completed = subprocess.run(command, check=True, capture_output=True)
    except subprocess.CalledProcessError as error:
        detail = error.stderr.decode("utf-8", errors="replace").strip()
        raise MerkleError(f"git {args[0]} failed: {detail}") from error
    return completed.stdout


def _split_nul(output: bytes) -> list[str]:
    return [item.decode("utf-8", errors="surrogateescape") for item in output.split(b"\0") if item]


def _read_rules(text: str | None) -> IgnoreRules:
    return IgnoreRules.parse(text) if text else IgnoreRules()


def _keep(path: str, rules: IgnoreRules) -> bool:
    return not is_secret_path(path) and not rules.excludes(path)


def build_view_from_commit(repo: Path, commit: str) -> MerkleView:
    """View of ``commit`` read straight from git objects."""
    try:
        rules_text = _git(repo, "show", f"{commit}:{IGNORE_FILE_NAME}").decode("utf-8")
    except MerkleError:
        rules_text = None
    rules = _read_rules(rules_text)

    leaves: dict[str, str] = {}
    for record in _split_nul(_git(repo, "ls-tree", "-r", "-z", "--full-tree", commit)):
        meta, _, path = record.partition("\t")
        mode, kind, oid = meta.split(" ")
        if mode == _GITLINK_MODE or kind != "blob":
            continue
        if _keep(path, rules):
            leaves[path] = oid
    return MerkleView.from_leaves(leaves, rules_digest=rules.digest)


def build_view_from_worktree(worktree: Path) -> MerkleView:
    """View of the files currently on disk, respecting .gitignore."""
    worktree = worktree.resolve()
    ignore_file = worktree / IGNORE_FILE_NAME
    rules = _read_rules(
        ignore_file.read_text(encoding="utf-8") if ignore_file.is_file() else None
    )

    indexed: dict[str, str] = {}
    for record in _split_nul(_git(worktree, "ls-files", "-z", "--stage")):
        meta, _, path = record.partition("\t")
        mode, oid, _stage = meta.split(" ")
        if mode != _GITLINK_MODE:
            indexed[path] = oid

    dirty = set(_split_nul(_git(worktree, "diff-files", "-z", "--name-only")))
    untracked = _split_nul(
        _git(worktree, "ls-files", "-z", "--others", "--exclude-standard")
    )

    leaves: dict[str, str] = {}
    for path in _candidate_paths(indexed, untracked):
        if not _keep(path, rules):
            continue
        absolute = worktree / path
        if not os.path.lexists(absolute):
            continue  # deleted from disk but still in the index
        if path in indexed and path not in dirty:
            leaves[path] = indexed[path]
            continue
        if absolute.is_symlink():
            content = os.readlink(absolute).encode("utf-8", errors="surrogateescape")
        elif absolute.is_file():
            content = absolute.read_bytes()
        else:
            continue
        leaves[path] = git_blob_id(content)
    return MerkleView.from_leaves(leaves, rules_digest=rules.digest)


def _candidate_paths(indexed: Mapping[str, str], untracked: Iterable[str]) -> list[str]:
    return sorted(set(indexed).union(untracked))


def _leaves_under(view: MerkleView, directory: str) -> list[str]:
    prefix = f"{directory}/"
    return [path for path in view.leaves if path.startswith(prefix)]


def diff_views(old: MerkleView, new: MerkleView) -> ViewDiff:
    """Walk only the subtrees whose hashes differ (Cursor's divergence walk)."""
    added: list[str] = []
    removed: list[str] = []
    changed: list[str] = []
    visited: set[str] = set()

    def walk(directory: str) -> None:
        visited.add(directory)
        if old.directories.get(directory) == new.directories.get(directory):
            return
        old_children = dict(old.children.get(directory, ()))
        new_children = dict(new.children.get(directory, ()))
        for name in sorted(set(old_children) | set(new_children)):
            path = f"{directory}/{name}" if directory else name
            before, after = old_children.get(name), new_children.get(name)
            if before == "t" and after == "t":
                walk(path)
                continue
            visited.add(path)
            if before == "b" and after == "b":
                if old.leaves[path] != new.leaves[path]:
                    changed.append(path)
                continue
            if before == "b":
                removed.append(path)
            elif before == "t":
                removed.extend(_leaves_under(old, path))
            if after == "b":
                added.append(path)
            elif after == "t":
                added.extend(_leaves_under(new, path))

    walk("")
    return ViewDiff(
        added=tuple(sorted(added)),
        removed=tuple(sorted(removed)),
        changed=tuple(sorted(changed)),
        visited_paths=frozenset(visited),
    )


def simhash(view: MerkleView, *, bits: int = SIMHASH_BITS) -> int:
    """Locality-sensitive fingerprint of a view's (path, blob) pairs.

    Views that share most files get fingerprints with a small Hamming
    distance, so a near-identical existing index can be found and reused.
    """
    if bits % 8 or not 0 < bits <= 256:
        raise ValueError("bits must be a multiple of 8 between 8 and 256")
    weights = [0] * bits
    for path, oid in view.leaves.items():
        feature = int.from_bytes(
            hashlib.sha256(f"{path}\0{oid}".encode("utf-8")).digest()[: bits // 8],
            "big",
        )
        for bit in range(bits):
            weights[bit] += 1 if feature >> bit & 1 else -1
    return sum(1 << bit for bit, weight in enumerate(weights) if weight > 0)


def simhash_similarity(left: int, right: int, *, bits: int = SIMHASH_BITS) -> float:
    return 1.0 - (left ^ right).bit_count() / bits
