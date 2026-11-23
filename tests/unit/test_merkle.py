import os
import tempfile
import unittest
from pathlib import Path

from odessus.merkle import (
    _CHUNK_STORE,
    ErrorRecord,
    MerkleTree,
    chunk_text,
    clear_chunk_cache,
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

    def test_incremental_update_matches_full_build(self):
        write(self.root, "sub/leaf.txt", "initial leaf content\n")
        before = MerkleTree.build(self.root)
        # Edit one file
        (self.root / "sub" / "leaf.txt").write_text("modified content", encoding="utf-8")
        incremental, diff = before.update(self.root)
        full = MerkleTree.build(self.root)
        self.assertEqual(incremental.root_hash, full.root_hash)
        self.assertEqual(diff.modified, ("sub/leaf.txt",))

    def test_error_provenance_and_trace(self):
        write(self.root, "sub/leaf.txt", "initial leaf content\n")
        tree = MerkleTree.build(self.root)
        culprit_chunks = tree.trace_error(("sub/leaf.txt",))
        self.assertTrue(len(culprit_chunks) > 0)
        record = ErrorRecord(
            failed_stage=1,
            culprit_paths=("sub/leaf.txt",),
            culprit_chunks=culprit_chunks,
            error_excerpt="Error at line 1",
            exit_code=1,
        )
        self.assertEqual(record.failed_stage, 1)
        self.assertEqual(record.culprit_paths, ("sub/leaf.txt",))
        self.assertEqual(record.culprit_chunks, culprit_chunks)
        self.assertEqual(record.exit_code, 1)

    def test_rollback_to_prior_tree(self):
        write(self.root, "sub/leaf.txt", "initial leaf content\n")
        before = MerkleTree.build(self.root)
        (self.root / "sub" / "leaf.txt").write_text("broken syntax", encoding="utf-8")
        after = MerkleTree.build(self.root)
        self.assertNotEqual(before.root_hash, after.root_hash)
        # Rollback
        before.rollback(self.root, "sub/leaf.txt")
        reverted = MerkleTree.build(self.root)
        self.assertEqual(before.file_hash("sub/leaf.txt"), reverted.file_hash("sub/leaf.txt"))

    def test_incremental_update_with_add_and_remove(self):
        write(self.root, "sub/leaf.txt", "initial\n")
        before = MerkleTree.build(self.root)
        write(self.root, "sub/new_file.txt", "new file\n")
        (self.root / "README.md").unlink()
        incremental, diff = before.update(self.root)
        full = MerkleTree.build(self.root)
        self.assertEqual(incremental.root_hash, full.root_hash)
        self.assertEqual(diff.added, ("sub/new_file.txt",))
        self.assertEqual(diff.removed, ("README.md",))

    def test_full_rollback_removes_added_files_and_restores_removed(self):
        write(self.root, "sub/leaf.txt", "initial\n")
        before = MerkleTree.build(self.root)
        write(self.root, "sub/added.txt", "added\n")
        (self.root / "README.md").unlink()
        (self.root / "sub" / "leaf.txt").write_text("corrupt\n", encoding="utf-8")
        # Full rollback
        before.rollback(self.root)
        reverted = MerkleTree.build(self.root)
        self.assertEqual(reverted.root_hash, before.root_hash)
        self.assertFalse((self.root / "sub" / "added.txt").exists())
        self.assertTrue((self.root / "README.md").exists())
        self.assertEqual((self.root / "sub" / "leaf.txt").read_text(encoding="utf-8"), "initial\n")

    def test_rollback_with_target_tree_signature(self):
        write(self.root, "sub/leaf.txt", "initial\n")
        before = MerkleTree.build(self.root)
        (self.root / "sub" / "leaf.txt").write_text("broken\n", encoding="utf-8")
        # Test class method call with 3 arguments: MerkleTree.rollback(before, self.root, "sub/leaf.txt")
        MerkleTree.rollback(before, self.root, "sub/leaf.txt")
        reverted = MerkleTree.build(self.root)
        self.assertEqual(reverted.file_hash("sub/leaf.txt"), before.file_hash("sub/leaf.txt"))

        # Test class method call with 2 arguments: MerkleTree.rollback(before, self.root)
        (self.root / "sub" / "leaf.txt").write_text("broken again\n", encoding="utf-8")
        MerkleTree.rollback(before, self.root)
        reverted2 = MerkleTree.build(self.root)
        self.assertEqual(reverted2.file_hash("sub/leaf.txt"), before.file_hash("sub/leaf.txt"))

    def test_rollback_preserves_secrets_and_excluded_directories(self):
        write(self.root, "sub/leaf.txt", "initial\n")
        write(self.root, ".env", "API_KEY=secret123\n")
        write(self.root, ".odessus/session.json", '{"session": 1}\n')
        write(self.root, "sub/.env.local", "LOCAL_SECRET=abc\n")
        write(self.root, "sub/.odessus/panes.json", "{}\n")
        before = MerkleTree.build(self.root)

        # Corrupt tracked file and add untracked file
        (self.root / "sub" / "leaf.txt").write_text("corrupted\n", encoding="utf-8")
        write(self.root, "sub/untracked.txt", "temp\n")

        # Full rollback
        before.rollback(self.root)
        self.assertEqual((self.root / "sub" / "leaf.txt").read_text(encoding="utf-8"), "initial\n")
        self.assertFalse((self.root / "sub" / "untracked.txt").exists())

        # Ensure secrets and excluded dirs are preserved
        self.assertTrue((self.root / ".env").exists())
        self.assertEqual((self.root / ".env").read_text(encoding="utf-8"), "API_KEY=secret123\n")
        self.assertTrue((self.root / ".odessus/session.json").exists())
        self.assertTrue((self.root / "sub/.env.local").exists())
        self.assertTrue((self.root / "sub/.odessus/panes.json").exists())

        # Also test scoped directory rollback preserves secrets & excluded dirs
        write(self.root, "sub/untracked.txt", "temp\n")
        before.rollback(self.root, "sub")
        self.assertFalse((self.root / "sub" / "untracked.txt").exists())
        self.assertTrue((self.root / "sub/.env.local").exists())
        self.assertTrue((self.root / "sub/.odessus/panes.json").exists())

    def test_rollback_handles_root_relative_paths(self):
        write(self.root, "sub/leaf.txt", "initial\n")
        before = MerkleTree.build(self.root)
        (self.root / "sub" / "leaf.txt").write_text("broken\n", encoding="utf-8")
        write(self.root, "added.txt", "added\n")

        # Rollback with "." does full workspace rollback without deleting workspace root
        before.rollback(self.root, ".")
        self.assertTrue(self.root.exists())
        self.assertEqual((self.root / "sub" / "leaf.txt").read_text(encoding="utf-8"), "initial\n")
        self.assertFalse((self.root / "added.txt").exists())

        # Rollback with "" also does full workspace rollback
        (self.root / "sub" / "leaf.txt").write_text("broken2\n", encoding="utf-8")
        before.rollback(self.root, "")
        self.assertTrue(self.root.exists())
        self.assertEqual((self.root / "sub" / "leaf.txt").read_text(encoding="utf-8"), "initial\n")

    def test_rollback_handles_file_replaced_by_directory(self):
        write(self.root, "sub/leaf.txt", "initial\n")
        before = MerkleTree.build(self.root)

        # Replace file with a directory
        (self.root / "sub" / "leaf.txt").unlink()
        (self.root / "sub" / "leaf.txt").mkdir()
        write(self.root, "sub/leaf.txt/nested.txt", "nested\n")

        # Rollback should cleanly remove conflicting directory and restore file
        before.rollback(self.root, "sub/leaf.txt")
        self.assertTrue((self.root / "sub" / "leaf.txt").is_file())
        self.assertEqual((self.root / "sub" / "leaf.txt").read_text(encoding="utf-8"), "initial\n")

    def test_rollback_dotfiles_and_safe_untracked_dir_removal(self):
        write(self.root, ".gitignore", "*.pyc\n__pycache__/\n")
        write(self.root, "sub/.config", "theme=dark\n")
        before = MerkleTree.build(self.root)
        self.assertIn(".gitignore", before.file_paths)
        self.assertIn("sub/.config", before.file_paths)

        # Modify dotfile and rollback specific dotfile
        (self.root / ".gitignore").write_text("corrupted\n", encoding="utf-8")
        before.rollback(self.root, ".gitignore")
        self.assertEqual((self.root / ".gitignore").read_text(encoding="utf-8"), "*.pyc\n__pycache__/\n")

        # Rollback nested dotfile
        (self.root / "sub/.config").write_text("corrupted\n", encoding="utf-8")
        before.rollback(self.root, "sub/.config")
        self.assertEqual((self.root / "sub/.config").read_text(encoding="utf-8"), "theme=dark\n")

        # Add an untracked directory containing an excluded dir and a secret file
        write(self.root, "untracked_dir/temp.txt", "temp\n")
        write(self.root, "untracked_dir/.env", "SECRET=xyz\n")
        write(self.root, "untracked_dir/.git/config", "repo\n")

        # Rollback untracked directory
        before.rollback(self.root, "untracked_dir")
        # Regular untracked file deleted
        self.assertFalse((self.root / "untracked_dir/temp.txt").exists())
        # Secret and excluded dir preserved
        self.assertTrue((self.root / "untracked_dir/.env").exists())
        self.assertTrue((self.root / "untracked_dir/.git/config").exists())

    def test_secrets_hashed_when_included_are_never_chunked_or_cached(self):
        clear_chunk_cache()
        write(self.root, ".env", "SUPER_SECRET_VALUE=dont_cache_me\n")
        write(self.root, ".env.example", "EXAMPLE_KEY=ok\n")
        tree = MerkleTree.build(self.root, exclude_secrets=False)
        self.assertIn(".env", tree.file_paths)
        self.assertIn(".env.example", tree.file_paths)
        self.assertEqual(tree.file_chunk_hashes(".env"), ())
        self.assertTrue(len(tree.file_chunk_hashes(".env.example")) > 0)
        self.assertFalse(any("SUPER_SECRET_VALUE" in v for v in _CHUNK_STORE.values()))
        # Also verify update() does not chunk secrets
        write(self.root, ".env", "SUPER_SECRET_VALUE=changed_secret\n")
        updated, diff = tree.update(self.root, exclude_secrets=False)
        self.assertIn(".env", diff.modified)
        self.assertEqual(updated.file_chunk_hashes(".env"), ())
        self.assertFalse(any("changed_secret" in v for v in _CHUNK_STORE.values()))

    def test_rollback_rejects_path_traversal(self):
        write(self.root, "sub/leaf.txt", "initial\n")
        tree = MerkleTree.build(self.root)
        with self.assertRaises(ValueError):
            tree.rollback(self.root, "../outside.txt")
        with self.assertRaises(ValueError):
            tree.rollback(self.root, "/etc/passwd")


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
