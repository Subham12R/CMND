import tempfile
import unittest
from pathlib import Path

from odessus.index.service import WorktreeIndexer
from odessus.index.store import IndexStore

from test_index_merkle import make_repo, write


class WorktreeIndexerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.repo = make_repo(root)
        self.store = IndexStore(root / "index.sqlite")
        self.addCleanup(self.store.close)
        self.indexer = WorktreeIndexer(self.store, self.repo)

    def test_first_refresh_indexes_and_reports_lexical_readiness(self):
        report = self.indexer.refresh()

        self.assertTrue(report.changed)
        self.assertEqual(report.diff, None)
        readiness = self.indexer.readiness()
        self.assertTrue(readiness.lexical_ready)
        self.assertEqual(readiness.semantic_fraction, 0.0)
        self.assertEqual(readiness.label, "lexical-only")

    def test_refresh_without_changes_is_a_no_op(self):
        self.indexer.refresh()
        report = self.indexer.refresh()

        self.assertFalse(report.changed)
        self.assertIsNone(report.sync)

    def test_refresh_after_edit_syncs_only_the_diff_and_drops_the_old_view(self):
        first = self.indexer.refresh()
        write(self.repo, "src/app.py", "def main():\n    return 'edited'\n")

        second = self.indexer.refresh()

        self.assertTrue(second.changed)
        self.assertEqual(second.diff.changed, ("src/app.py",))
        self.assertEqual(second.sync.new_blobs, 1)
        self.assertFalse(self.store.has_view(first.root))
        self.assertEqual(
            [hit.path for hit in self.indexer.search_literal("'edited'")],
            ["src/app.py"],
        )

    def test_pinned_views_survive_refresh(self):
        first = self.indexer.refresh()
        self.indexer.pin(first.root)
        write(self.repo, "README.md", "# changed\n")

        self.indexer.refresh()

        self.assertTrue(self.store.has_view(first.root))
        self.assertEqual(
            [hit.path for hit in self.store.search_literal(first.root, "# demo")],
            ["README.md"],
        )

    def test_search_before_first_refresh_is_an_error(self):
        with self.assertRaises(RuntimeError):
            self.indexer.search_literal("main")


if __name__ == "__main__":
    unittest.main()
