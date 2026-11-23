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
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

DEFAULT_EXCLUDED_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".odessus",
        "node_modules",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".turbo",
        ".parcel-cache",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".build",
        "DerivedData",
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
    ".netrc",
    ".npmrc",
    ".pypirc",
    "credentials.json",
    "secrets.env",
)
_SECRET_NAME_EXCEPTIONS = frozenset(
    {".env.example", ".env.sample", ".env.template", ".env.dist"}
)
_READ_CHUNK = 1024 * 1024
_FILE, _LINK, _DIR = "F", "L", "D"


def _is_secret_name(name: str) -> bool:
    if name in _SECRET_NAME_EXCEPTIONS:
        return False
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
class Chunk:
    index: int
    text: str
    digest: str


MAX_CHUNK_CACHE_ENTRIES = 8192
MAX_CHUNK_CACHE_BYTES = 32 * 1024 * 1024
_CHUNK_STORE: OrderedDict[str, str] = OrderedDict()
_CHUNK_STORE_BYTES = 0
_CHUNK_LOCK = threading.Lock()


def _cache_put(digest: str, text: str) -> None:
    global _CHUNK_STORE_BYTES
    text_bytes = len(text.encode("utf-8", "surrogateescape"))
    if text_bytes > MAX_CHUNK_CACHE_BYTES:
        return
    with _CHUNK_LOCK:
        if digest in _CHUNK_STORE:
            _CHUNK_STORE.move_to_end(digest)
            return
        _CHUNK_STORE[digest] = text
        _CHUNK_STORE_BYTES += text_bytes
        while (
            len(_CHUNK_STORE) > MAX_CHUNK_CACHE_ENTRIES
            or _CHUNK_STORE_BYTES > MAX_CHUNK_CACHE_BYTES
        ):
            _, evicted = _CHUNK_STORE.popitem(last=False)
            _CHUNK_STORE_BYTES -= len(evicted.encode("utf-8", "surrogateescape"))


def _cache_get(digest: str) -> str | None:
    with _CHUNK_LOCK:
        value = _CHUNK_STORE.get(digest)
        if value is not None:
            _CHUNK_STORE.move_to_end(digest)
        return value


def clear_chunk_cache() -> None:
    global _CHUNK_STORE_BYTES
    with _CHUNK_LOCK:
        _CHUNK_STORE.clear()
        _CHUNK_STORE_BYTES = 0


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
    chunks: list[Chunk] = []
    for index, piece in enumerate(pieces):
        digest = hashlib.sha256(piece.encode("utf-8", "surrogateescape")).hexdigest()
        _cache_put(digest, piece)
        chunks.append(Chunk(index, piece, digest))
    return chunks


def _chunk_and_cache_file(path: Path) -> tuple[str, ...]:
    try:
        with path.open("r", encoding="utf-8", errors="surrogateescape") as handle:
            text = handle.read()
    except OSError:
        return ()
    chunks = chunk_text(text)
    if not chunks:
        empty_digest = hashlib.sha256(b"").hexdigest()
        _cache_put(empty_digest, "")
        return (empty_digest,)
    return tuple(c.digest for c in chunks)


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


@dataclass(frozen=True, slots=True)
class ErrorRecord:
    failed_stage: int
    culprit_paths: tuple[str, ...]
    culprit_chunks: tuple[str, ...]
    error_excerpt: str
    exit_code: int

    def document(self) -> dict[str, Any]:
        return {
            "failed_stage": self.failed_stage,
            "culprit_paths": list(self.culprit_paths),
            "culprit_chunks": list(self.culprit_chunks),
            "error_excerpt": self.error_excerpt,
            "exit_code": self.exit_code,
        }


@dataclass(slots=True)
class MerkleTree:
    root_hash: str
    _dirs: dict[str, dict[str, tuple[str, str]]] = field(repr=False)
    _dir_hashes: dict[str, str] = field(repr=False)
    _files: dict[str, str] = field(repr=False)
    skipped: tuple[str, ...] = ()
    _mtimes: dict[str, tuple[int, int]] = field(default_factory=dict, repr=False)
    _file_chunks: dict[str, tuple[str, ...]] = field(default_factory=dict, repr=False)
    _symlinks: dict[str, str] = field(default_factory=dict, repr=False)
    _root_path: Path | None = field(default=None, repr=False)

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
        mtimes: dict[str, tuple[int, int]] = {}
        file_chunks: dict[str, tuple[str, ...]] = {}
        symlinks: dict[str, str] = {}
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
                    st = child.stat(follow_symlinks=False)
                    mode = st.st_mode
                except OSError:
                    skipped.append(child_relative)
                    continue
                if stat.S_ISLNK(mode):
                    if exclude_secrets and _is_secret_name(name):
                        continue
                    try:
                        target = os.readlink(child.path)
                    except OSError:
                        skipped.append(child_relative)
                        continue
                    symlinks[child_relative] = target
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
                    mtimes[child_relative] = (st.st_mtime_ns, st.st_size)
                    if not _is_secret_name(name):
                        file_chunks[child_relative] = _chunk_and_cache_file(Path(child.path))
            dirs[relative] = entries
            dir_hashes[relative] = _hash_directory(entries)
            return dir_hashes[relative]

        root_hash = walk(root, "")
        return cls(
            root_hash,
            dirs,
            dir_hashes,
            files,
            tuple(sorted(skipped)),
            mtimes,
            file_chunks,
            symlinks,
            root,
        )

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

    def file_chunk_hashes(self, path: str) -> tuple[str, ...]:
        return self._file_chunks.get(path, ())

    def trace_error(self, error_paths: tuple[str, ...]) -> tuple[str, ...]:
        """Resolves culprit paths to specific chunk hashes."""
        chunks: list[str] = []
        for path in error_paths:
            if _is_secret_name(Path(path).name):
                continue
            if path in self._file_chunks:
                chunks.extend(self._file_chunks[path])
            elif self._root_path is not None:
                full_path = self._root_path / path
                if full_path.is_file():
                    chunks.extend(_chunk_and_cache_file(full_path))
        return tuple(dict.fromkeys(chunks))

    def update(
        self,
        new_root: Path,
        *,
        excluded_directories: frozenset[str] = DEFAULT_EXCLUDED_DIRECTORIES,
        exclude_relative: frozenset[str] = frozenset(),
        exclude_secrets: bool = True,
    ) -> tuple["MerkleTree", TreeDiff]:
        """Incremental subtree re-hashing comparing mtime and child digests."""
        root = new_root.expanduser().resolve()
        if not root.is_dir():
            raise NotADirectoryError(root)

        dirs: dict[str, dict[str, tuple[str, str]]] = {}
        dir_hashes: dict[str, str] = {}
        files: dict[str, str] = {}
        mtimes: dict[str, tuple[int, int]] = {}
        file_chunks: dict[str, tuple[str, ...]] = {}
        symlinks: dict[str, str] = {}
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
                    st = child.stat(follow_symlinks=False)
                    mode = st.st_mode
                except OSError:
                    skipped.append(child_relative)
                    continue
                if stat.S_ISLNK(mode):
                    if exclude_secrets and _is_secret_name(name):
                        continue
                    try:
                        target = os.readlink(child.path)
                    except OSError:
                        skipped.append(child_relative)
                        continue
                    symlinks[child_relative] = target
                    if (
                        child_relative in self._symlinks
                        and self._symlinks[child_relative] == target
                        and child_relative in self._files
                    ):
                        link_hash = self._files[child_relative]
                    else:
                        link_hash = _hash_link(Path(child.path))
                    entries[name] = (_LINK, link_hash)
                    files[child_relative] = link_hash
                elif stat.S_ISDIR(mode):
                    if name in excluded_directories:
                        continue
                    entries[name] = (_DIR, walk(Path(child.path), child_relative))
                elif stat.S_ISREG(mode):
                    if exclude_secrets and _is_secret_name(name):
                        continue
                    file_stat = (st.st_mtime_ns, st.st_size)
                    mtimes[child_relative] = file_stat
                    if (
                        child_relative in self._mtimes
                        and self._mtimes[child_relative] == file_stat
                        and child_relative in self._files
                    ):
                        file_hash = self._files[child_relative]
                        entries[name] = (_FILE, file_hash)
                        files[child_relative] = file_hash
                        if not _is_secret_name(name):
                            if child_relative in self._file_chunks:
                                file_chunks[child_relative] = self._file_chunks[child_relative]
                            else:
                                file_chunks[child_relative] = _chunk_and_cache_file(Path(child.path))
                    else:
                        try:
                            file_hash = _hash_file(Path(child.path))
                        except OSError:
                            skipped.append(child_relative)
                            continue
                        entries[name] = (_FILE, file_hash)
                        files[child_relative] = file_hash
                        if not _is_secret_name(name):
                            file_chunks[child_relative] = _chunk_and_cache_file(Path(child.path))
            dirs[relative] = entries
            if relative in self._dirs and entries == self._dirs[relative] and relative in self._dir_hashes:
                dir_hashes[relative] = self._dir_hashes[relative]
            else:
                dir_hashes[relative] = _hash_directory(entries)
            return dir_hashes[relative]

        root_hash = walk(root, "")
        new_tree = MerkleTree(
            root_hash,
            dirs,
            dir_hashes,
            files,
            tuple(sorted(skipped)),
            mtimes,
            file_chunks,
            symlinks,
            root,
        )
        return new_tree, self.diff(new_tree)

    def rollback(
        self,
        target_or_root: "MerkleTree" | Path,
        workspace_root_or_path: Path | str | None = None,
        relative_path: str | None = None,
    ) -> None:
        """Reverts workspace files to match a prior Merkle root.

        Supports:
          - `prior_tree.rollback(workspace_root, relative_path=None)`
          - `MerkleTree.rollback(target_tree, workspace_root, relative_path=None)`
          - `current_tree.rollback(target_tree, workspace_root, relative_path=None)`
        """
        if isinstance(target_or_root, MerkleTree):
            target_tree = target_or_root
            workspace_root = Path(workspace_root_or_path) if workspace_root_or_path is not None else Path(".")
            rel_path = relative_path
        else:
            target_tree = self
            workspace_root = Path(target_or_root)
            rel_path = str(workspace_root_or_path) if workspace_root_or_path is not None else None

        workspace_root = workspace_root.expanduser().resolve()
        if not workspace_root.is_dir():
            raise NotADirectoryError(workspace_root)

        # Normalize relative path preserving leading dots in filenames
        rel_normalized: str | None = None
        if rel_path is not None:
            cleaned = str(rel_path).strip()
            if cleaned and cleaned not in (".", "/"):
                if os.path.isabs(cleaned):
                    abs_cand = Path(cleaned).resolve()
                    if abs_cand == workspace_root:
                        cleaned = "."
                    elif abs_cand.is_relative_to(workspace_root):
                        cleaned = abs_cand.relative_to(workspace_root).as_posix()
                    else:
                        raise ValueError(f"rollback path escapes workspace: {rel_path}")
                if cleaned != ".":
                    norm = os.path.normpath(cleaned)
                    if norm == ".." or norm.startswith("../") or norm.startswith("..\\"):
                        raise ValueError(f"rollback path escapes workspace: {rel_path}")
                    if norm and norm != ".":
                        lexical = Path(os.path.abspath(str(workspace_root / norm)))
                        if lexical != workspace_root and not lexical.is_relative_to(workspace_root):
                            raise ValueError(f"rollback path escapes workspace: {rel_path}")
                        parent_resolved = (workspace_root / norm).parent.resolve()
                        if parent_resolved != workspace_root and not parent_resolved.is_relative_to(workspace_root):
                            raise ValueError(f"rollback path escapes workspace: {rel_path}")
                        rel_normalized = norm

        def is_excluded_dir_path(p: Path) -> bool:
            return any(part in DEFAULT_EXCLUDED_DIRECTORIES for part in p.parts)

        def safe_remove_directory(dir_path: Path) -> None:
            if is_excluded_dir_path(dir_path) or _is_secret_name(dir_path.name):
                return
            for root_dir, dirs, files in os.walk(dir_path, topdown=True):
                cur_dir = Path(root_dir)
                kept_dirs = []
                for d in dirs:
                    if d in DEFAULT_EXCLUDED_DIRECTORIES:
                        continue
                    d_path = cur_dir / d
                    if d_path.is_symlink():
                        if not _is_secret_name(d):
                            d_path.unlink()
                        continue
                    kept_dirs.append(d)
                dirs[:] = kept_dirs
                for f in files:
                    if _is_secret_name(f):
                        continue
                    file_path = cur_dir / f
                    if file_path.is_symlink() or file_path.is_file():
                        file_path.unlink()
            for root_dir, dirs, files in os.walk(dir_path, topdown=False):
                cur_dir = Path(root_dir)
                if cur_dir == workspace_root or is_excluded_dir_path(cur_dir):
                    continue
                try:
                    if not any(cur_dir.iterdir()):
                        cur_dir.rmdir()
                except OSError:
                    pass

        def restore_file(rel: str) -> None:
            dest = workspace_root / rel
            # Ensure parent directories exist, unlinking any non-directory file/symlink blocking parents
            parent = dest.parent
            parts_to_check = []
            cur = parent
            while cur != workspace_root and cur.is_relative_to(workspace_root):
                parts_to_check.append(cur)
                cur = cur.parent
            for d in reversed(parts_to_check):
                if d.is_file() or d.is_symlink():
                    d.unlink()
            dest.parent.mkdir(parents=True, exist_ok=True)

            # If dest is currently a directory, remove non-excluded files since we are restoring a file/symlink
            if dest.is_dir() and not dest.is_symlink():
                safe_remove_directory(dest)
            elif dest.is_file() or dest.is_symlink():
                dest.unlink()

            if rel in target_tree._symlinks:
                os.symlink(target_tree._symlinks[rel], dest)
            else:
                chunk_digests = target_tree._file_chunks.get(rel, ())
                content = "".join(_cache_get(d) or "" for d in chunk_digests)
                dest.write_bytes(content.encode("utf-8", "surrogateescape"))

        def remove_file(dest: Path) -> None:
            if dest.name in DEFAULT_EXCLUDED_DIRECTORIES or _is_secret_name(dest.name):
                return
            if dest.is_symlink() or dest.is_file():
                dest.unlink()

        def clean_empty_parents(path: Path) -> None:
            cur = path.parent
            while cur != workspace_root and cur.is_relative_to(workspace_root):
                if cur.name in DEFAULT_EXCLUDED_DIRECTORIES:
                    break
                try:
                    if not any(cur.iterdir()):
                        cur.rmdir()
                        cur = cur.parent
                    else:
                        break
                except OSError:
                    break

        if rel_normalized is not None:
            prefix = f"{rel_normalized}/"
            matching = [p for p in target_tree._files if p == rel_normalized or p.startswith(prefix)]
            if matching:
                for p in matching:
                    restore_file(p)
                # If rel_normalized was a directory on disk, prune excluded directories and secrets
                target_disk_path = workspace_root / rel_normalized
                if target_disk_path.is_dir() and not target_disk_path.is_symlink():
                    for root_dir, dirs, files in os.walk(target_disk_path, topdown=True):
                        dirs[:] = [d for d in dirs if d not in DEFAULT_EXCLUDED_DIRECTORIES]
                        cur_dir = Path(root_dir)
                        for f in files:
                            if _is_secret_name(f):
                                continue
                            file_path = cur_dir / f
                            item_rel = file_path.relative_to(workspace_root).as_posix()
                            if item_rel not in target_tree._files:
                                remove_file(file_path)
                    for root_dir, dirs, files in os.walk(target_disk_path, topdown=False):
                        cur_dir = Path(root_dir)
                        if cur_dir == workspace_root or is_excluded_dir_path(cur_dir):
                            continue
                        try:
                            if not any(cur_dir.iterdir()):
                                cur_dir.rmdir()
                        except OSError:
                            pass
            else:
                dest = workspace_root / rel_normalized
                if dest.name not in DEFAULT_EXCLUDED_DIRECTORIES and not _is_secret_name(dest.name):
                    if dest.is_symlink() or dest.is_file():
                        dest.unlink()
                        clean_empty_parents(dest)
                    elif dest.is_dir():
                        safe_remove_directory(dest)
                        clean_empty_parents(dest)
        else:
            # Full workspace rollback: remove untracked files, skipping excluded dirs & secrets
            for root_dir, dirs, files in os.walk(workspace_root, topdown=True):
                dirs[:] = [d for d in dirs if d not in DEFAULT_EXCLUDED_DIRECTORIES]
                cur_dir = Path(root_dir)
                for f in files:
                    if _is_secret_name(f):
                        continue
                    file_path = cur_dir / f
                    rel = file_path.relative_to(workspace_root).as_posix()
                    if rel not in target_tree._files:
                        remove_file(file_path)
            for root_dir, dirs, files in os.walk(workspace_root, topdown=False):
                cur_dir = Path(root_dir)
                if cur_dir == workspace_root or is_excluded_dir_path(cur_dir):
                    continue
                try:
                    if not any(cur_dir.iterdir()):
                        cur_dir.rmdir()
                except OSError:
                    pass
            for p in target_tree._files:
                restore_file(p)

    def to_dict(self) -> dict[str, Any]:
        return {
            "root_hash": self.root_hash,
            "dirs": {
                d: {name: list(entry) for name, entry in entries.items()}
                for d, entries in self._dirs.items()
            },
            "dir_hashes": self._dir_hashes,
            "files": self._files,
            "skipped": list(self.skipped),
            "mtimes": {p: list(m) for p, m in self._mtimes.items()},
            "file_chunks": {p: list(chunks) for p, chunks in self._file_chunks.items()},
            "symlinks": self._symlinks,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, root_path: Path | None = None) -> "MerkleTree":
        dirs = {
            d: {name: (entry[0], entry[1]) for name, entry in entries.items()}
            for d, entries in data.get("dirs", {}).items()
        }
        mtimes = {
            p: (int(m[0]), int(m[1])) for p, m in data.get("mtimes", {}).items()
        }
        file_chunks = {
            p: tuple(chunks) for p, chunks in data.get("file_chunks", {}).items()
        }
        return cls(
            root_hash=str(data["root_hash"]),
            _dirs=dirs,
            _dir_hashes=dict(data.get("dir_hashes", {})),
            _files=dict(data.get("files", {})),
            skipped=tuple(data.get("skipped", ())),
            _mtimes=mtimes,
            _file_chunks=file_chunks,
            _symlinks=dict(data.get("symlinks", {})),
            _root_path=root_path,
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


def possession_filter(
    results: Iterable[tuple[str, str]], tree: MerkleTree
) -> list[tuple[str, str]]:
    """Keep only (path, content-hash) results the local tree can prove it holds."""
    return [
        (path, digest)
        for path, digest in results
        if tree.file_hash(path) == digest
    ]
