import subprocess
import tempfile
import unittest
from pathlib import Path

from odessus.index.merkle import build_view_from_commit, build_view_from_worktree, simhash
from odessus.index.store import IndexStore, commit_reader, worktree_reader

from test_index_merkle import git, make_repo, write


class IndexStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = make_repo(self.root)
        self.store = IndexStore(self.root / "index.sqlite")
        self.addCleanup(self.store.close)

    def sync_worktree(self, worktree: Path):
        view = build_view_from_worktree(worktree)
        return view, self.store.sync_view(view, worktree_reader(worktree))

    def add_worktree(self, name: str) -> Path:
        path = self.root / name
        git(self.repo, "worktree", "add", "-q", "-b", f"odessus/{name}", str(path))
        return path

    def test_first_sync_chunks_every_text_blob(self):
        view, report = self.sync_worktree(self.repo)

        self.assertEqual(report.new_blobs, len(view.leaves))
        self.assertEqual(report.reused_blobs, 0)
        self.assertGreater(report.new_chunks, 0)
        self.assertTrue(self.store.has_view(view.root))

    def test_new_worktree_reuses_every_blob_and_reads_nothing(self):
        self.sync_worktree(self.repo)
        worktree = self.add_worktree("plan-a")
        reads = []

        def counting_reader(path, blob):
            reads.append(path)
            return worktree_reader(worktree)(path, blob)

        view = build_view_from_worktree(worktree)
        report = self.store.sync_view(view, counting_reader)

        self.assertEqual(report.new_blobs, 0)
        self.assertEqual(report.reused_blobs, len(view.leaves))
        self.assertEqual(reads, [])

    def test_editing_one_file_reads_and_chunks_only_that_file(self):
        self.sync_worktree(self.repo)
        write(self.repo, "src/app.py", "def main():\n    return 42\n")
        reads = []

        def counting_reader(path, blob):
            reads.append(path)
            return worktree_reader(self.repo)(path, blob)

        view = build_view_from_worktree(self.repo)
        report = self.store.sync_view(view, counting_reader)

        self.assertEqual(reads, ["src/app.py"])
        self.assertEqual(report.new_blobs, 1)

    def test_literal_search_returns_exact_lines_from_the_callers_view(self):
        view, _ = self.sync_worktree(self.repo)

        hits = self.store.search_literal(view.root, "upper()")

        self.assertEqual([(hit.path, hit.line) for hit in hits], [("src/util/strings.py", 2)])
        self.assertEqual(hits[0].text.strip(), "return s.upper()")
        self.assertEqual(hits[0].symbol, "shout")

    def test_search_never_returns_another_views_unlanded_code(self):
        main_view, _ = self.sync_worktree(self.repo)
        worktree = self.add_worktree("plan-b")
        write(worktree, "src/secret_feature.py", "def unlanded_marker():\n    return 7\n")
        plan_view, _ = self.sync_worktree(worktree)

        self.assertEqual(
            [hit.path for hit in self.store.search_literal(plan_view.root, "unlanded_marker")],
            ["src/secret_feature.py"],
        )
        self.assertEqual(self.store.search_literal(main_view.root, "unlanded_marker"), [])

    def test_search_is_case_sensitive_and_handles_short_needles(self):
        view, _ = self.sync_worktree(self.repo)

        self.assertEqual(self.store.search_literal(view.root, "UPPER()"), [])
        short = self.store.search_literal(view.root, "s)")
        self.assertIn(("src/util/strings.py", 1), [(hit.path, hit.line) for hit in short])

    def test_search_handles_quotes_and_fts_syntax_in_needles(self):
        write(self.repo, "src/q.py", 'X = "a OR b" AND NOT "c*"\n')
        view, _ = self.sync_worktree(self.repo)

        hits = self.store.search_literal(view.root, '"a OR b" AND NOT')
        self.assertEqual([(hit.path, hit.line) for hit in hits], [("src/q.py", 1)])

    def test_commit_views_index_from_git_objects(self):
        view = build_view_from_commit(self.repo, "HEAD")
        self.store.sync_view(view, commit_reader(self.repo))

        hits = self.store.search_literal(view.root, "return 1")
        self.assertEqual([hit.path for hit in hits], ["src/app.py"])

    def test_blob_content_that_does_not_match_its_id_is_not_indexed(self):
        view = build_view_from_worktree(self.repo)
        report = self.store.sync_view(view, lambda path, blob: b"tampered content\n")

        self.assertEqual(report.new_blobs, 0)
        self.assertEqual(report.unverified_blobs, len(view.leaves))
        self.assertEqual(self.store.search_literal(view.root, "tampered"), [])

    def test_drop_view_and_gc_remove_unreferenced_content(self):
        main_view, _ = self.sync_worktree(self.repo)
        postings_before = self.store._db.execute("SELECT COUNT(*) FROM regex_grams").fetchone()[0]
        worktree = self.add_worktree("plan-c")
        write(worktree, "only_here.py", "ONLY_HERE = 1\n")
        plan_view, _ = self.sync_worktree(worktree)

        self.store.drop_view(plan_view.root)
        removed = self.store.gc()

        self.assertFalse(self.store.has_view(plan_view.root))
        self.assertEqual(removed.blobs, 1)
        self.assertGreaterEqual(removed.chunks, 1)
        self.assertTrue(self.store.search_literal(main_view.root, "return 1"))
        postings_after = self.store._db.execute("SELECT COUNT(*) FROM regex_grams").fetchone()[0]
        self.assertEqual(postings_after, postings_before)

    def test_views_larger_than_one_lookup_batch_sync(self):
        from odessus.index.merkle import MerkleView, git_blob_id

        contents = {f"gen/f{i}.txt": f"line {i}\n".encode() for i in range(1_200)}
        view = MerkleView.from_leaves({path: git_blob_id(data) for path, data in contents.items()})

        first = self.store.sync_view(view, lambda path, blob: contents[path])
        second = self.store.sync_view(view, lambda path, blob: contents[path])

        self.assertEqual(first.new_blobs, 1_200)
        self.assertEqual(second.reused_blobs, 1_200)
        self.assertEqual(
            [(hit.path, hit.line) for hit in self.store.search_literal(view.root, "line 1199")],
            [("gen/f1199.txt", 1)],
        )

    def test_most_similar_view_finds_the_near_duplicate(self):
        main_view, _ = self.sync_worktree(self.repo)
        other = self.root / "other"
        other.mkdir()
        git(other, "init", "-q", "-b", "main")
        for index in range(30):
            write(other, f"lib/m{index}.rs", f"fn m{index}() {{}}\n")
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "other")
        self.sync_worktree(other)

        worktree = self.add_worktree("plan-d")
        write(worktree, "src/app.py", "def main():\n    return 9\n")
        candidate = build_view_from_worktree(worktree)

        match = self.store.most_similar_view(simhash(candidate))
        self.assertIsNotNone(match)
        self.assertEqual(match.root, main_view.root)


if __name__ == "__main__":
    unittest.main()
