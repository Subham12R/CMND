"""Merkle-tree workspace fingerprint for incremental indexing and change evidence.

Design follows the publicly described Cursor approach (file = SHA-256 of
content, directory = hash over its children, sync by descending only into
differing subtrees, a similarity hash for seeding new indexes, and a
proof-of-possession filter on shared results). Nothing here reads a vendor
binary; it is an independent implementation of the published design.

Security properties kept on purpose:

* symlinks are hashed by target text and never followed;
* VCS metadata, dependency trees and secret-looking files are excluded from
  the index by default (change detection can opt secrets back in, hashed only);
* hashes are domain-separated so a file can never collide with a directory.
"""

from __future__ import annotations

import fnmatch
import hashlib
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

DEFAULT_EXCLUDED_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".odessus",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
    }
)
SECRET_FILE_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.keystore",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "secrets.env",
)
_READ_CHUNK = 1024 * 1024
_FILE, _LINK, _DIR = "F", "L", "D"


def _is_secret_name(name: str) -> bool:
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_FILE_PATTERNS)


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256(b"F\0")
    with path.open("rb") as handle:
        while chunk := handle.read(_READ_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _hash_link(path: Path) -> str:
    return hashlib.sha256(b"L\0" + os.readlink(path).encode("utf-8", "surrogateescape")).hexdigest()


def _hash_directory(entries: dict[str, tuple[str, str]]) -> str:
    digest = hashlib.sha256(b"D\0")
    for name in sorted(entries):
        kind, child = entries[name]
        digest.update(f"{kind}\0{name}\0{child}\n".encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


@dataclass(frozen=True, slots=True)
class TreeDiff:
    added: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    modified: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.modified)

    def document(self) -> dict[str, list[str]]:
        return {
            "added": list(self.added),
            "removed": list(self.removed),
            "modified": list(self.modified),
        }


@dataclass(slots=True)
class MerkleTree:
    root_hash: str
    _dirs: dict[str, dict[str, tuple[str, str]]] = field(repr=False)
    _dir_hashes: dict[str, str] = field(repr=False)
    _files: dict[str, str] = field(repr=False)
    skipped: tuple[str, ...] = ()

    @classmethod
    def build(
        cls,
        root: Path,
        *,
        excluded_directories: frozenset[str] = DEFAULT_EXCLUDED_DIRECTORIES,
        exclude_relative: frozenset[str] = frozenset(),
        exclude_secrets: bool = True,
    ) -> "MerkleTree":
        root = root.expanduser().resolve()
        if not root.is_dir():
            raise NotADirectoryError(root)

        dirs: dict[str, dict[str, tuple[str, str]]] = {}
        dir_hashes: dict[str, str] = {}
        files: dict[str, str] = {}
        skipped: list[str] = []

        def walk(directory: Path, relative: str) -> str:
            entries: dict[str, tuple[str, str]] = {}
            try:
                children = sorted(os.scandir(directory), key=lambda item: item.name)
            except OSError:
                skipped.append(relative or ".")
                children = []
            for child in children:
                name = child.name
                child_relative = f"{relative}/{name}" if relative else name
                if child_relative in exclude_relative:
                    continue
                try:
                    mode = child.stat(follow_symlinks=False).st_mode
                except OSError:
                    skipped.append(child_relative)
                    continue
                if stat.S_ISLNK(mode):
                    if exclude_secrets and _is_secret_name(name):
                        continue
                    entries[name] = (_LINK, _hash_link(Path(child.path)))
                    files[child_relative] = entries[name][1]
                elif stat.S_ISDIR(mode):
                    if name in excluded_directories:
                        continue
                    entries[name] = (_DIR, walk(Path(child.path), child_relative))
                elif stat.S_ISREG(mode):
                    if exclude_secrets and _is_secret_name(name):
                        continue
                    try:
                        entries[name] = (_FILE, _hash_file(Path(child.path)))
                    except OSError:
                        skipped.append(child_relative)
                        continue
                    files[child_relative] = entries[name][1]
            dirs[relative] = entries
            dir_hashes[relative] = _hash_directory(entries)
            return dir_hashes[relative]

        root_hash = walk(root, "")
        return cls(root_hash, dirs, dir_hashes, files, tuple(sorted(skipped)))

    @property
    def file_paths(self) -> tuple[str, ...]:
        return tuple(sorted(self._files))

    def file_hash(self, path: str) -> str | None:
        return self._files.get(path)

    def directory_hash(self, path: str) -> str | None:
        return self._dir_hashes.get(path)

    def _files_under(self, directory: str) -> list[str]:
        prefix = f"{directory}/" if directory else ""
        return [path for path in self._files if path.startswith(prefix)]

    def diff(
        self,
        other: "MerkleTree",
        *,
        on_visit: Callable[[str], None] | None = None,
    ) -> TreeDiff:
        """Compare two trees, descending only into directories whose hash differs."""
        added: list[str] = []
        removed: list[str] = []
        modified: list[str] = []

        def under(tree: "MerkleTree", relative: str, kind: str) -> list[str]:
            return tree._files_under(relative) if kind == _DIR else [relative]

        def visit(relative: str) -> None:
            if on_visit is not None:
                on_visit(relative)
            mine = self._dirs.get(relative, {})
            theirs = other._dirs.get(relative, {})
            for name in sorted(set(mine) | set(theirs)):
                child = f"{relative}/{name}" if relative else name
                left, right = mine.get(name), theirs.get(name)
                if left is None:
                    added.extend(under(other, child, right[0]))
                elif right is None:
                    removed.extend(under(self, child, left[0]))
                elif left == right:
                    continue
                elif left[0] != right[0] and _DIR in (left[0], right[0]):
                    removed.extend(under(self, child, left[0]))
                    added.extend(under(other, child, right[0]))
                elif left[0] == _DIR:
                    visit(child)
                else:
                    modified.append(child)

        if self.root_hash != other.root_hash:
            visit("")
        return TreeDiff(
            tuple(sorted(added)), tuple(sorted(removed)), tuple(sorted(modified))
        )

    def simhash(self) -> int:
        """64-bit similarity hash over file content hashes (rename-insensitive)."""
        if not self._files:
            return 0
        votes = [0] * 64
        for content_hash in self._files.values():
            value = int(content_hash[:16], 16)
            for bit in range(64):
                votes[bit] += 1 if value >> bit & 1 else -1
        return sum(1 << bit for bit, vote in enumerate(votes) if vote > 0)


def hamming_distance(left: int, right: int) -> int:
    return (left ^ right).bit_count()


@dataclass(frozen=True, slots=True)
class Chunk:
    index: int
    text: str
    digest: str


def chunk_text(text: str, *, max_lines: int = 40, max_chars: int = 2000) -> list[Chunk]:
    """Line-bounded chunks keyed by content hash, so unchanged chunks hit a cache.

    Boundaries are fixed by line count: an in-place edit leaves every other
    chunk's digest untouched; inserting or deleting lines shifts later chunks.
    """
    if max_lines < 1 or max_chars < 1:
        raise ValueError("chunk bounds must be positive")
    pieces: list[str] = []
    buffer: list[str] = []
    for line in text.splitlines(keepends=True):
        for start in range(0, max(len(line), 1), max_chars):
            buffer.append(line[start : start + max_chars])
            if len(buffer) >= max_lines:
                pieces.append("".join(buffer))
                buffer = []
    if buffer:
        pieces.append("".join(buffer))
    return [
        Chunk(index, piece, hashlib.sha256(piece.encode("utf-8", "surrogateescape")).hexdigest())
        for index, piece in enumerate(pieces)
    ]


def possession_filter(
    results: Iterable[tuple[str, str]], tree: MerkleTree
) -> list[tuple[str, str]]:
    """Keep only (path, content-hash) results the local tree can prove it holds."""
    return [
        (path, digest)
        for path, digest in results
        if tree.file_hash(path) == digest
    ]
