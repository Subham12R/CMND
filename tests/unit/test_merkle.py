import os
import tempfile
import unittest
from pathlib import Path

from odessus.merkle import (
    MerkleTree,
    chunk_text,
    hamming_distance,
    possession_filter,
)


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class MerkleTreeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "repo"
        write(self.root, "src/app.py", "print('a')\n")
        write(self.root, "src/lib/util.py", "x = 1\n")
        write(self.root, "README.md", "hello\n")

    def test_identical_trees_have_identical_roots(self):
        other = Path(self._tmp.name) / "copy"
        write(other, "src/app.py", "print('a')\n")
        write(other, "src/lib/util.py", "x = 1\n")
        write(other, "README.md", "hello\n")
        self.assertEqual(
            MerkleTree.build(self.root).root_hash,
            MerkleTree.build(other).root_hash,
        )

    def test_edit_changes_only_ancestors(self):
        before = MerkleTree.build(self.root)
        write(self.root, "src/lib/util.py", "x = 2\n")
        after = MerkleTree.build(self.root)

        self.assertNotEqual(before.root_hash, after.root_hash)
        self.assertNotEqual(before.directory_hash("src/lib"), after.directory_hash("src/lib"))
        self.assertNotEqual(before.directory_hash("src"), after.directory_hash("src"))
        self.assertEqual(before.file_hash("src/app.py"), after.file_hash("src/app.py"))
        self.assertEqual(before.file_hash("README.md"), after.file_hash("README.md"))

    def test_diff_reports_added_removed_modified(self):
        before = MerkleTree.build(self.root)
        write(self.root, "src/lib/util.py", "x = 2\n")
        write(self.root, "src/new.py", "n = 1\n")
        (self.root / "README.md").unlink()
        diff = before.diff(MerkleTree.build(self.root))

        self.assertEqual(diff.added, ("src/new.py",))
        self.assertEqual(diff.removed, ("README.md",))
        self.assertEqual(diff.modified, ("src/lib/util.py",))
        self.assertFalse(diff.empty)

    def test_diff_of_equal_trees_is_empty(self):
        tree = MerkleTree.build(self.root)
        self.assertTrue(tree.diff(MerkleTree.build(self.root)).empty)

    def test_diff_does_not_descend_into_equal_subtrees(self):
        before = MerkleTree.build(self.root)
        write(self.root, "README.md", "changed\n")
        after = MerkleTree.build(self.root)
        visited = []
        before.diff(after, on_visit=visited.append)
        self.assertNotIn("src", visited)
        self.assertIn("", visited)

    def test_default_excludes_skip_vcs_dependencies_and_secrets(self):
        write(self.root, ".git/config", "[core]\n")
        write(self.root, "node_modules/x/index.js", "1\n")
        write(self.root, ".env", "TOKEN=abc\n")
        write(self.root, "deploy/id_rsa", "PRIVATE\n")
        write(self.root, "certs/server.pem", "PEM\n")
        paths = set(MerkleTree.build(self.root).file_paths)
        self.assertEqual(
            paths, {"src/app.py", "src/lib/util.py", "README.md"}
        )

    def test_secrets_can_be_included_for_change_detection(self):
        write(self.root, ".env", "TOKEN=abc\n")
        paths = set(MerkleTree.build(self.root, exclude_secrets=False).file_paths)
        self.assertIn(".env", paths)

    def test_symlinks_are_hashed_by_target_and_never_followed(self):
        outside = Path(self._tmp.name) / "outside.txt"
        outside.write_text("secret outside\n", encoding="utf-8")
        os.symlink(outside, self.root / "link.txt")
        tree = MerkleTree.build(self.root)
        self.assertIn("link.txt", tree.file_paths)
        outside.write_text("changed outside\n", encoding="utf-8")
        self.assertEqual(
            tree.file_hash("link.txt"),
            MerkleTree.build(self.root).file_hash("link.txt"),
        )

    def test_file_and_directory_hashes_are_domain_separated(self):
        a = Path(self._tmp.name) / "a"
        b = Path(self._tmp.name) / "b"
        write(a, "x", "")
        (b / "x").mkdir(parents=True)
        self.assertNotEqual(
            MerkleTree.build(a).root_hash, MerkleTree.build(b).root_hash
        )

    def test_missing_root_is_rejected(self):
        with self.assertRaises(NotADirectoryError):
            MerkleTree.build(self.root / "nope")


class SimhashTests(unittest.TestCase):
    def test_similar_trees_are_closer_than_unrelated_trees(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "base"
            near = Path(tmp) / "near"
            far = Path(tmp) / "far"
            for index in range(40):
                write(base, f"f{index}.txt", f"content {index}\n")
                write(near, f"f{index}.txt", f"content {index}\n")
                write(far, f"g{index}.txt", f"other {index * 7}\n")
            write(near, "f0.txt", "edited\n")

            base_hash = MerkleTree.build(base).simhash()
            near_distance = hamming_distance(base_hash, MerkleTree.build(near).simhash())
            far_distance = hamming_distance(base_hash, MerkleTree.build(far).simhash())

            self.assertLess(near_distance, far_distance)
            self.assertLessEqual(near_distance, 14)

    def test_empty_tree_simhash_is_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(MerkleTree.build(Path(tmp)).simhash(), 0)


class ChunkAndPossessionTests(unittest.TestCase):
    def test_chunk_hashes_are_content_addressed_and_stable(self):
        text = "".join(f"line {n}\n" for n in range(200))
        first = chunk_text(text, max_lines=20)
        second = chunk_text(text, max_lines=20)
        self.assertEqual([c.digest for c in first], [c.digest for c in second])
        self.assertEqual(len(first), 10)
        self.assertTrue(all(len(c.text) <= 2000 for c in first))
        self.assertEqual("".join(c.text for c in first), text)

    def test_editing_one_chunk_leaves_other_chunk_hashes_unchanged(self):
        lines = [f"line {n}\n" for n in range(200)]
        original = chunk_text("".join(lines), max_lines=20)
        lines[0] = "edited first line\n"
        edited = chunk_text("".join(lines), max_lines=20)
        self.assertNotEqual(original[0].digest, edited[0].digest)
        self.assertEqual(original[-1].digest, edited[-1].digest)

    def test_possession_filter_drops_results_the_client_cannot_prove(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "a.py", "one\n")
            tree = MerkleTree.build(root)
            good = ("a.py", tree.file_hash("a.py"))
            stale = ("a.py", "0" * 64)
            unknown = ("other.py", "1" * 64)
            self.assertEqual(
                possession_filter([good, stale, unknown], tree), [good]
            )


if __name__ == "__main__":
    unittest.main()
