"""Content-addressed index store in SQLite.

Views reference blobs, blobs reference chunks, and chunks carry the text and
the FTS5 trigram index. Content is keyed only by hashes, so any number of
worktrees and checkpoints share it, and a view only ever needs work for blobs
the store hasn't seen. Every query is filtered to one view, so a caller can
only find code that exists in its own view (the local equivalent of Cursor's
content proofs).
"""

from __future__ import annotations

import os
import re
import sqlite3
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from odessus.index.chunks import chunk_blob, language_for_path
from odessus.index.embeddings import EmbeddingBackend, EmbeddingModel, EmbeddingUnavailable, truncate_and_normalize
from odessus.index.postings import decode_postings, encode_postings
from odessus.index.regex_index import ANY, index_grams, plan_regex
from odessus.index.merkle import SIMHASH_BITS, MerkleView, git_blob_id, simhash, simhash_similarity


BlobReader = Callable[[str, str], bytes]
_SCHEMA_VERSION = 1
_LOOKUP_BATCH = 500
_EMBED_BATCH = 32


@dataclass(frozen=True, slots=True)
class SyncReport:
    new_blobs: int
    reused_blobs: int
    unverified_blobs: int
    new_chunks: int


@dataclass(frozen=True, slots=True)
class GcReport:
    blobs: int
    chunks: int


@dataclass(frozen=True, slots=True)
class LiteralHit:
    path: str
    line: int
    text: str
    symbol: str | None


@dataclass(frozen=True, slots=True)
class RegexHit:
    path: str
    line: int
    text: str


@dataclass(frozen=True, slots=True)
class SemanticHit:
    path: str
    start_line: int
    end_line: int
    symbol: str | None
    score: float


@dataclass(frozen=True, slots=True)
class SimilarView:
    root: str
    similarity: float


def worktree_reader(worktree: Path) -> BlobReader:
    def read(path: str, blob: str) -> bytes:
        absolute = worktree / path
        if absolute.is_symlink():
            return os.readlink(absolute).encode("utf-8", errors="surrogateescape")
        return absolute.read_bytes()

    return read


def commit_reader(repo: Path) -> BlobReader:
    def read(path: str, blob: str) -> bytes:
        return subprocess.run(
            ["git", "-C", str(repo), "cat-file", "blob", blob],
            check=True,
            capture_output=True,
        ).stdout

    return read


class IndexStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self.vector_extension = _load_sqlite_vec(self._db)
        self._create_schema()

    def close(self) -> None:
        self._db.close()

    def _create_schema(self) -> None:
        with self._db:
            self._db.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS views (
                    root TEXT PRIMARY KEY,
                    rules_digest TEXT NOT NULL,
                    simhash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS view_entries (
                    root TEXT NOT NULL REFERENCES views(root) ON DELETE CASCADE,
                    path TEXT NOT NULL,
                    blob TEXT NOT NULL,
                    PRIMARY KEY (root, path)
                );
                CREATE INDEX IF NOT EXISTS view_entries_blob ON view_entries(blob);
                CREATE TABLE IF NOT EXISTS blobs (
                    blob_no INTEGER PRIMARY KEY AUTOINCREMENT,
                    blob TEXT NOT NULL UNIQUE,
                    language TEXT NOT NULL,
                    chunk_count INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    chunk_id TEXT PRIMARY KEY,
                    language TEXT NOT NULL,
                    chunker TEXT NOT NULL,
                    text TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS blob_chunks (
                    blob TEXT NOT NULL REFERENCES blobs(blob) ON DELETE CASCADE,
                    ordinal INTEGER NOT NULL,
                    chunk_id TEXT NOT NULL REFERENCES chunks(chunk_id),
                    start_line INTEGER NOT NULL,
                    end_line INTEGER NOT NULL,
                    symbol TEXT,
                    kind TEXT NOT NULL,
                    PRIMARY KEY (blob, ordinal)
                );
                CREATE INDEX IF NOT EXISTS blob_chunks_chunk ON blob_chunks(chunk_id);
                CREATE TABLE IF NOT EXISTS regex_postings (
                    gram INTEGER PRIMARY KEY,
                    blobs BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chunk_vectors (
                    chunk_id TEXT NOT NULL REFERENCES chunks(chunk_id) ON DELETE CASCADE,
                    model_key TEXT NOT NULL,
                    vector BLOB NOT NULL,
                    PRIMARY KEY (chunk_id, model_key)
                );
                """
            )
            self._db.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
                (str(_SCHEMA_VERSION),),
            )

    def has_view(self, root: str) -> bool:
        return self._db.execute("SELECT 1 FROM views WHERE root = ?", (root,)).fetchone() is not None

    def sync_view(self, view: MerkleView, read_blob: BlobReader) -> SyncReport:
        """Record ``view`` and index only the blobs the store hasn't seen."""
        known = self._known_blobs(set(view.leaves.values()))

        new_blobs = reused = unverified = new_chunks = 0
        indexed_entries: list[tuple[str, str, str]] = []
        seen_in_this_sync: set[str] = set()
        pending: dict[int, list[int]] = {}
        with self._db:
            for path, blob in view.leaves.items():
                if blob in known or blob in seen_in_this_sync:
                    reused += blob in known
                    indexed_entries.append((view.root, path, blob))
                    continue
                content = read_blob(path, blob)
                if git_blob_id(content) != blob:
                    unverified += 1
                    continue
                new_chunks += self._insert_blob(path, blob, content, pending)
                seen_in_this_sync.add(blob)
                new_blobs += 1
                indexed_entries.append((view.root, path, blob))

            self._merge_postings(pending)
            self._db.execute(
                "INSERT OR REPLACE INTO views(root, rules_digest, simhash) VALUES (?, ?, ?)",
                (view.root, view.rules_digest, format(simhash(view), "x")),
            )
            self._db.execute("DELETE FROM view_entries WHERE root = ?", (view.root,))
            self._db.executemany(
                "INSERT INTO view_entries(root, path, blob) VALUES (?, ?, ?)",
                indexed_entries,
            )
        return SyncReport(new_blobs, reused, unverified, new_chunks)

    def _known_blobs(self, blobs: set[str]) -> set[str]:
        known: set[str] = set()
        ordered = sorted(blobs)
        for start in range(0, len(ordered), _LOOKUP_BATCH):
            batch = ordered[start : start + _LOOKUP_BATCH]
            known.update(
                row[0]
                for row in self._db.execute(
                    f"SELECT blob FROM blobs WHERE blob IN ({','.join('?' * len(batch))})",
                    batch,
                )
            )
        return known

    def _merge_postings(self, additions: dict[int, list[int]], removals: dict[int, set[int]] | None = None) -> None:
        """Read-modify-write each touched posting list once per sync or GC."""
        grams = sorted(set(additions) | set(removals or ()))
        for start in range(0, len(grams), _LOOKUP_BATCH):
            batch = grams[start : start + _LOOKUP_BATCH]
            existing = dict(
                self._db.execute(
                    f"SELECT gram, blobs FROM regex_postings WHERE gram IN ({','.join('?' * len(batch))})",
                    batch,
                )
            )
            writes, deletes = [], []
            for gram in batch:
                numbers = set(decode_postings(existing[gram])) if gram in existing else set()
                numbers.update(additions.get(gram, ()))
                numbers.difference_update((removals or {}).get(gram, ()))
                if numbers:
                    writes.append((gram, encode_postings(numbers)))
                elif gram in existing:
                    deletes.append((gram,))
            self._db.executemany("INSERT OR REPLACE INTO regex_postings(gram, blobs) VALUES (?, ?)", writes)
            self._db.executemany("DELETE FROM regex_postings WHERE gram = ?", deletes)

    def posting_stats(self) -> tuple[int, int]:
        """(distinct grams, total postings) across the regex index."""
        grams = postings = 0
        for (data,) in self._db.execute("SELECT blobs FROM regex_postings"):
            grams += 1
            postings += len(decode_postings(data))
        return grams, postings

    def _insert_blob(self, path: str, blob: str, content: bytes, pending: dict[int, list[int]]) -> int:
        chunks = chunk_blob(path, content)
        self._db.execute(
            "INSERT OR IGNORE INTO blobs(blob, language, chunk_count) VALUES (?, ?, ?)",
            (blob, language_for_path(path), len(chunks)),
        )
        if chunks:
            (blob_no,) = self._db.execute("SELECT blob_no FROM blobs WHERE blob = ?", (blob,)).fetchone()
            for gram in index_grams(content):
                pending.setdefault(gram, []).append(blob_no)
        inserted = 0
        for ordinal, chunk in enumerate(chunks):
            cursor = self._db.execute(
                "INSERT OR IGNORE INTO chunks(chunk_id, language, chunker, text) VALUES (?, ?, ?, ?)",
                (chunk.chunk_id, chunk.language, chunk.chunker, chunk.text),
            )
            if cursor.rowcount:
                inserted += 1
            self._db.execute(
                "INSERT OR IGNORE INTO blob_chunks"
                "(blob, ordinal, chunk_id, start_line, end_line, symbol, kind) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (blob, ordinal, chunk.chunk_id, chunk.start_line, chunk.end_line, chunk.symbol, chunk.kind),
            )
        return inserted

    def search_literal(self, root: str, needle: str, *, limit: int = 100) -> list[LiteralHit]:
        """Case-sensitive substring search limited to one view.

        The regex index prunes candidate blobs (needles shorter than a trigram
        can't be pruned and scan the view); each line is then checked exactly.
        """
        if not needle or "\n" in needle:
            raise ValueError("needle must be a non-empty single line")
        candidates = self._evaluate(plan_regex(re.escape(needle)))
        rows = self._db.execute(
            """
            SELECT ve.path, b.blob_no, bc.start_line, bc.symbol, c.text
            FROM view_entries ve
            JOIN blobs b ON b.blob = ve.blob
            JOIN blob_chunks bc ON bc.blob = ve.blob
            JOIN chunks c ON c.chunk_id = bc.chunk_id
            WHERE ve.root = ?
            ORDER BY ve.path, bc.start_line
            """,
            (root,),
        )
        hits: list[LiteralHit] = []
        for path, blob_no, start_line, symbol, text in rows:
            if candidates is not None and blob_no not in candidates:
                continue
            for offset, line in enumerate(text.splitlines()):
                if needle in line:
                    hits.append(LiteralHit(path, start_line + offset, line, symbol))
                    if len(hits) >= limit:
                        return hits
        return hits

    def embed_pending(
        self,
        model: EmbeddingModel,
        backend: EmbeddingBackend,
        *,
        limit: int | None = None,
    ) -> int:
        """Embed chunks referenced by any view that have no vector for ``model``.

        Vectors are keyed by chunk id, so each distinct chunk is embedded once
        no matter how many worktrees, checkpoints, or paths contain it.
        """
        rows = self._db.execute(
            """
            SELECT c.chunk_id, c.text FROM chunks c
            WHERE c.chunk_id IN (
                SELECT bc.chunk_id FROM blob_chunks bc
                JOIN view_entries ve ON ve.blob = bc.blob
            )
            AND NOT EXISTS (
                SELECT 1 FROM chunk_vectors v
                WHERE v.chunk_id = c.chunk_id AND v.model_key = ?
            )
            ORDER BY c.chunk_id
            """ + (" LIMIT ?" if limit is not None else ""),
            (model.key,) + ((limit,) if limit is not None else ()),
        ).fetchall()

        embedded = 0
        for start in range(0, len(rows), _EMBED_BATCH):
            batch = rows[start : start + _EMBED_BATCH]
            vectors = backend.embed([model.document_text(text) for _, text in batch])
            if len(vectors) != len(batch):
                raise EmbeddingUnavailable("backend returned the wrong number of vectors")
            packed = [
                (chunk_id, model.key, _pack(truncate_and_normalize(vector, model.dimensions)))
                for (chunk_id, _), vector in zip(batch, vectors)
            ]
            with self._db:
                self._db.executemany(
                    "INSERT OR REPLACE INTO chunk_vectors(chunk_id, model_key, vector) VALUES (?, ?, ?)",
                    packed,
                )
            embedded += len(packed)
        return embedded

    def semantic_coverage(self, root: str, model: EmbeddingModel) -> float:
        total, covered = self._db.execute(
            """
            SELECT COUNT(DISTINCT bc.chunk_id),
                   COUNT(DISTINCT v.chunk_id)
            FROM view_entries ve
            JOIN blob_chunks bc ON bc.blob = ve.blob
            LEFT JOIN chunk_vectors v ON v.chunk_id = bc.chunk_id AND v.model_key = ?
            WHERE ve.root = ?
            """,
            (model.key, root),
        ).fetchone()
        return covered / total if total else 0.0

    def search_semantic(
        self,
        root: str,
        query: str,
        model: EmbeddingModel,
        backend: EmbeddingBackend,
        *,
        k: int = 10,
    ) -> list[SemanticHit]:
        """Nearest chunks to ``query`` among the chunks of one view."""
        if not query.strip():
            raise ValueError("query must not be blank")
        if k <= 0:
            raise ValueError("k must be positive")
        vectors = backend.embed([model.query_text(query)])
        if len(vectors) != 1:
            raise EmbeddingUnavailable("backend returned the wrong number of vectors")
        query_vector = truncate_and_normalize(vectors[0], model.dimensions)

        base = """
            FROM view_entries ve
            JOIN blob_chunks bc ON bc.blob = ve.blob
            JOIN chunk_vectors v ON v.chunk_id = bc.chunk_id AND v.model_key = ?
            WHERE ve.root = ?
        """
        if self.vector_extension:
            rows = self._db.execute(
                "SELECT ve.path, bc.start_line, bc.end_line, bc.symbol, "
                "1.0 - vec_distance_cosine(v.vector, ?) AS score "
                + base
                + " ORDER BY score DESC, ve.path, bc.start_line LIMIT ?",
                (_pack(query_vector), model.key, root, k),
            ).fetchall()
            return [SemanticHit(*row) for row in rows]

        scored = []
        for path, start, end, symbol, blob in self._db.execute(
            "SELECT ve.path, bc.start_line, bc.end_line, bc.symbol, v.vector " + base,
            (model.key, root),
        ):
            vector = _unpack(blob)
            scored.append(SemanticHit(path, start, end, symbol, sum(a * b for a, b in zip(query_vector, vector))))
        scored.sort(key=lambda hit: (-hit.score, hit.path, hit.start_line))
        return scored[:k]

    def blob_text(self, blob: str) -> str | None:
        """A blob's text rebuilt from its chunks (they cover every line exactly once)."""
        rows = self._db.execute(
            "SELECT c.text FROM blob_chunks bc JOIN chunks c ON c.chunk_id = bc.chunk_id "
            "WHERE bc.blob = ? ORDER BY bc.ordinal",
            (blob,),
        ).fetchall()
        return "".join(row[0] for row in rows) if rows else None

    def _gram_postings(self, gram: int) -> bytes:
        row = self._db.execute("SELECT blobs FROM regex_postings WHERE gram = ?", (gram,)).fetchone()
        return row[0] if row else b""

    def _gram_blobs(self, gram: int) -> set[int]:
        return set(decode_postings(self._gram_postings(gram)))

    def _gram_cost(self, gram: int) -> int:
        # Encoded length tracks list length closely and avoids decoding to sort.
        return len(self._gram_postings(gram))

    def _evaluate(self, query) -> set[int] | None:
        """Blobs that may match ``query``; None means "all blobs" (no pruning)."""
        if query == ANY:
            return None
        kind = query[0]
        if kind == "gram":
            return self._gram_blobs(query[1])
        if kind == "or":
            result: set[int] = set()
            for part in query[1]:
                part_result = self._evaluate(part)
                if part_result is None:
                    return None
                result |= part_result
            return result
        # AND: most selective terms first; stop as soon as nothing is left.
        ordered = sorted(query[1], key=lambda part: self._gram_cost(part[1]) if part[0] == "gram" else 1 << 62)
        result = None
        for part in ordered:
            part_result = self._evaluate(part)
            if part_result is None:
                continue
            result = part_result if result is None else result & part_result
            if not result:
                return set()
        return result

    def regex_candidates(self, root: str, pattern: str, flags: int = 0) -> set[str] | None:
        """Paths in the view that may match; None when the index can't prune."""
        blob_numbers = self._evaluate(plan_regex(pattern, flags))
        if blob_numbers is None:
            return None
        rows = self._db.execute(
            "SELECT ve.path, b.blob_no FROM view_entries ve JOIN blobs b ON b.blob = ve.blob WHERE ve.root = ?",
            (root,),
        )
        return {path for path, blob_no in rows if blob_no in blob_numbers}

    def search_regex(
        self,
        root: str,
        pattern: str,
        reader: BlobReader | None = None,
        *,
        flags: int = 0,
        limit: int = 1000,
    ) -> list[RegexHit]:
        """Line-oriented regex search over one view, verified with Python's re.

        Text comes from the view's own blobs, never the current disk, so an old
        view can't see newer edits. Text blobs too large to chunk are verified
        only when ``reader`` is given (their content is checked against the
        blob id first).
        """
        compiled = re.compile(pattern, flags | re.MULTILINE)
        candidates = self._evaluate(plan_regex(pattern, flags))
        hits: list[RegexHit] = []
        rows = self._db.execute(
            "SELECT ve.path, ve.blob, b.blob_no, b.chunk_count FROM view_entries ve "
            "JOIN blobs b ON b.blob = ve.blob WHERE ve.root = ? ORDER BY ve.path",
            (root,),
        ).fetchall()
        for path, blob, blob_no, chunk_count in rows:
            if candidates is not None and chunk_count and blob_no not in candidates:
                continue
            text = self.blob_text(blob) if chunk_count else self._read_unchunked(path, blob, reader)
            if text is None:
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                if compiled.search(line):
                    hits.append(RegexHit(path, number, line))
                    if len(hits) >= limit:
                        return hits
        return hits

    @staticmethod
    def _read_unchunked(path: str, blob: str, reader: BlobReader | None) -> str | None:
        if reader is None:
            return None
        content = reader(path, blob)
        if git_blob_id(content) != blob or b"\0" in content[:8192]:
            return None  # changed since indexing, or binary
        return content.decode("utf-8", errors="replace")

    def drop_view(self, root: str) -> None:
        with self._db:
            self._db.execute("DELETE FROM views WHERE root = ?", (root,))

    def gc(self) -> GcReport:
        """Remove blobs no view references, then chunks no blob references."""
        with self._db:
            doomed = self._db.execute(
                "SELECT blob, blob_no FROM blobs WHERE blob NOT IN (SELECT DISTINCT blob FROM view_entries)"
            ).fetchall()
            removals: dict[int, set[int]] = {}
            for blob, blob_no in doomed:
                # Recompute this blob's grams to find its posting lists. Any postings
                # left behind (e.g. undecodable bytes) only widen candidates, and
                # AUTOINCREMENT never reuses a blob_no.
                text = self.blob_text(blob)
                if text is not None:
                    for gram in index_grams(text.encode("utf-8")):
                        removals.setdefault(gram, set()).add(blob_no)
            self._merge_postings({}, removals)
            blobs = self._db.execute(
                "DELETE FROM blobs WHERE blob NOT IN (SELECT DISTINCT blob FROM view_entries)"
            ).rowcount
            orphaned = [
                row[0]
                for row in self._db.execute(
                    "SELECT chunk_id FROM chunks WHERE chunk_id NOT IN "
                    "(SELECT DISTINCT chunk_id FROM blob_chunks)"
                )
            ]
            self._db.executemany("DELETE FROM chunks WHERE chunk_id = ?", [(c,) for c in orphaned])
        return GcReport(blobs=blobs, chunks=len(orphaned))

    def most_similar_view(self, fingerprint: int, *, minimum: float = 0.75) -> SimilarView | None:
        best: SimilarView | None = None
        for root, stored in self._db.execute("SELECT root, simhash FROM views"):
            similarity = simhash_similarity(fingerprint, int(stored, 16), bits=SIMHASH_BITS)
            if similarity >= minimum and (best is None or similarity > best.similarity):
                best = SimilarView(root, similarity)
        return best


def _pack(vector: list[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def _unpack(blob: bytes) -> list[float]:
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))


def _load_sqlite_vec(connection: sqlite3.Connection) -> bool:
    """Load sqlite-vec when available; search falls back to Python otherwise."""
    try:
        import sqlite_vec
    except ImportError:
        return False
    try:
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
    except (AttributeError, sqlite3.OperationalError):
        return False
    finally:
        try:
            connection.enable_load_extension(False)
        except AttributeError:
            pass
    return True
