#!/usr/bin/env python3
"""Benchmark the codebase index on a git worktree and check it against brute force.

    uv run python scripts/index-bench.py [REPO] [--keep DB]

Builds a fresh index (in a temporary directory unless --keep is given),
reports build time and on-disk size, then runs each pattern through the
regex index and through a full in-memory scan. Exits 1 if any result differs.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

from odessus.index.merkle import build_view_from_worktree
from odessus.index.store import IndexStore, worktree_reader


PATTERNS = (
    r"def\s+refresh\(", r"sparse_gram_spans", r"LocalRouter", r"(?i)seatbelt",
    r"TODO|FIXME", r"\bEXIT_BLOCKED\b", r"import (json|re)$", r"egress_proxy_binary",
    r"func \w+\(", r"ODESSUS_[A-Z_]+", r"merge_local_main", r"\.schema\.json",
    r"[0-9a-f]{40}", r"class \w+Tests\(", r"zzz_no_such_token_zzz", r"return None",
)


def _database_bytes(path: Path) -> tuple[int, int]:
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.execute("VACUUM")
    postings = connection.execute(
        "SELECT COALESCE(SUM(pgsize), 0) FROM dbstat WHERE name = 'regex_postings'"
    ).fetchone()[0]
    connection.close()
    return path.stat().st_size, postings


def run(repo: Path, database: Path) -> int:
    store = IndexStore(database)
    started = time.perf_counter()
    view = build_view_from_worktree(repo)
    report = store.sync_view(view, worktree_reader(repo))
    build_seconds = time.perf_counter() - started
    grams, postings = store.posting_stats()

    texts = {path: store.blob_text(blob) for path, blob in view.leaves.items()}
    texts = {path: text for path, text in texts.items() if text is not None}
    source_bytes = sum(len(text.encode("utf-8")) for text in texts.values())

    mismatches = 0
    rows = []
    for pattern in PATTERNS:
        compiled = re.compile(pattern, re.MULTILINE)
        scan_start = time.perf_counter()
        expected = [
            (path, number)
            for path in sorted(texts)
            for number, line in enumerate(texts[path].splitlines(), start=1)
            if compiled.search(line)
        ]
        scan_ms = (time.perf_counter() - scan_start) * 1000
        index_start = time.perf_counter()
        hits = store.search_regex(view.root, pattern)
        index_ms = (time.perf_counter() - index_start) * 1000
        candidates = store.regex_candidates(view.root, pattern)
        same = [(hit.path, hit.line) for hit in hits] == expected
        mismatches += not same
        pruned = "all" if candidates is None else f"{len(candidates)}/{len(view.leaves)}"
        rows.append((same, pattern, len(expected), pruned, index_ms, scan_ms))
    store.close()

    total_bytes, posting_bytes = _database_bytes(database)
    print(
        f"files={len(view.leaves)} indexed_source={source_bytes / 1e6:.2f} MB "
        f"build={build_seconds:.2f}s new_blobs={report.new_blobs}"
    )
    print(
        f"grams={grams:,} postings={postings:,} postings_table={posting_bytes / 1e6:.2f} MB "
        f"database={total_bytes / 1e6:.2f} MB ({total_bytes / max(source_bytes, 1):.1f}x source)"
    )
    for same, pattern, count, pruned, index_ms, scan_ms in rows:
        print(
            f"{'OK ' if same else 'BAD'} {pattern:28} hits={count:4} candidates={pruned:>8} "
            f"index={index_ms:6.1f}ms scan={scan_ms:6.1f}ms"
        )
    print(f"mismatches={mismatches}")
    return 1 if mismatches else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("repo", nargs="?", type=Path, default=Path.cwd())
    parser.add_argument("--keep", type=Path, help="write the index here instead of a temp dir")
    args = parser.parse_args()
    if args.keep:
        return run(args.repo.resolve(), args.keep)
    with tempfile.TemporaryDirectory() as directory:
        return run(args.repo.resolve(), Path(directory) / "index.sqlite")


if __name__ == "__main__":
    sys.exit(main())
