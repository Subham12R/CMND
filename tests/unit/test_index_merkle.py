import subprocess
import tempfile
import unittest
from pathlib import Path

from odessus.index.merkle import (
    MerkleView,
    build_view_from_commit,
    build_view_from_worktree,
    diff_views,
    simhash,
    simhash_similarity,
)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "HOME": str(repo),
            "PATH": "/usr/bin:/bin:/opt/homebrew/bin",
        },
    ).stdout


def write(repo: Path, relative: str, text: str) -> None:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo, "README.md", "# demo\n")
    write(repo, "src/app.py", "def main():\n    return 1\n")
    write(repo, "src/util/strings.py", "def shout(s):\n    return s.upper()\n")
    write(repo, "docs/guide.md", "guide\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    return repo


class MerkleViewTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_repo(Path(self._tmp.name))

    def test_commit_view_uses_git_blob_ids_for_leaves(self):
        view = build_view_from_commit(self.repo, "HEAD")
        blob = git(self.repo, "rev-parse", "HEAD:src/app.py").strip()

        self.assertEqual(view.leaves["src/app.py"], blob)
        self.assertEqual(
            sorted(view.leaves),
            ["README.md", "docs/guide.md", "src/app.py", "src/util/strings.py"],
        )
        self.assertEqual(len(view.root), 64)

    def test_clean_worktree_view_equals_commit_view(self):
        commit_view = build_view_from_commit(self.repo, "HEAD")
        worktree_view = build_view_from_worktree(self.repo)

        self.assertEqual(worktree_view.root, commit_view.root)

    def test_edit_changes_only_the_file_and_its_ancestors(self):
        before = build_view_from_worktree(self.repo)
        write(self.repo, "src/util/strings.py", "def shout(s):\n    return s.upper() + '!'\n")
        after = build_view_from_worktree(self.repo)

        changed_dirs = {
            path for path in before.directories
            if before.directories[path] != after.directories[path]
        }
        self.assertEqual(changed_dirs, {"", "src", "src/util"})
        self.assertNotEqual(before.root, after.root)
        self.assertEqual(before.directories["docs"], after.directories["docs"])

    def test_untracked_files_are_included_and_ignored_files_are_not(self):
        write(self.repo, ".gitignore", "build/\n")
        write(self.repo, "build/out.txt", "artifact\n")
        write(self.repo, "src/new.py", "x = 1\n")
        view = build_view_from_worktree(self.repo)

        self.assertIn("src/new.py", view.leaves)
        self.assertIn(".gitignore", view.leaves)
        self.assertNotIn("build/out.txt", view.leaves)

    def test_deleted_tracked_file_is_absent(self):
        (self.repo / "docs" / "guide.md").unlink()
        view = build_view_from_worktree(self.repo)

        self.assertNotIn("docs/guide.md", view.leaves)
        self.assertNotIn("docs", view.directories)

    def test_secret_files_never_enter_a_view(self):
        write(self.repo, ".env", "TOKEN=abc\n")
        write(self.repo, "config/.env.local", "TOKEN=abc\n")
        write(self.repo, "keys/server.pem", "-----BEGIN-----\n")
        write(self.repo, "id_ed25519", "key\n")
        git(self.repo, "add", "-f", ".env", "keys/server.pem")
        git(self.repo, "commit", "-q", "-m", "oops secrets")

        for view in (
            build_view_from_worktree(self.repo),
            build_view_from_commit(self.repo, "HEAD"),
        ):
            with self.subTest(root=view.root[:8]):
                for secret in (".env", "config/.env.local", "keys/server.pem", "id_ed25519"):
                    self.assertNotIn(secret, view.leaves)

    def test_odessusignore_rules_exclude_paths_and_change_identity(self):
        before = build_view_from_worktree(self.repo)
        write(self.repo, ".odessusignore", "docs/\n*.md\n")
        after = build_view_from_worktree(self.repo)

        self.assertNotIn("docs/guide.md", after.leaves)
        self.assertNotIn("README.md", after.leaves)
        self.assertIn("src/app.py", after.leaves)
        self.assertNotEqual(before.rules_digest, after.rules_digest)

    def test_root_is_stable_across_rebuilds_and_clones(self):
        clone = Path(self._tmp.name) / "clone"
        subprocess.run(
            ["git", "clone", "-q", str(self.repo), str(clone)],
            check=True,
            capture_output=True,
        )

        self.assertEqual(
            build_view_from_worktree(self.repo).root,
            build_view_from_worktree(clone).root,
        )


class DiffTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = make_repo(Path(self._tmp.name))

    def test_identical_views_compare_only_the_root(self):
        view = build_view_from_worktree(self.repo)
        result = diff_views(view, view)

        self.assertEqual(result.added, ())
        self.assertEqual(result.removed, ())
        self.assertEqual(result.changed, ())
        self.assertEqual(result.nodes_visited, 1)

    def test_diff_reports_added_removed_changed_and_skips_equal_subtrees(self):
        before = build_view_from_worktree(self.repo)
        write(self.repo, "src/app.py", "def main():\n    return 2\n")
        write(self.repo, "src/extra.py", "y = 2\n")
        (self.repo / "README.md").unlink()
        after = build_view_from_worktree(self.repo)

        result = diff_views(before, after)

        self.assertEqual(result.added, ("src/extra.py",))
        self.assertEqual(result.removed, ("README.md",))
        self.assertEqual(result.changed, ("src/app.py",))
        # docs/ and src/util/ are equal subtrees and are never descended into.
        self.assertNotIn("docs/guide.md", result.visited_paths)
        self.assertNotIn("src/util/strings.py", result.visited_paths)

    def test_whole_directory_added_or_removed(self):
        before = build_view_from_worktree(self.repo)
        write(self.repo, "pkg/a/b.py", "b = 1\n")
        after = build_view_from_worktree(self.repo)

        self.assertEqual(diff_views(before, after).added, ("pkg/a/b.py",))
        self.assertEqual(diff_views(after, before).removed, ("pkg/a/b.py",))


class SimhashTests(unittest.TestCase):
    def _view(self, leaves: dict[str, str]) -> MerkleView:
        return MerkleView.from_leaves(leaves)

    def test_identical_views_have_identical_simhash(self):
        leaves = {f"src/f{i}.py": f"{i:040x}" for i in range(200)}
        self.assertEqual(simhash(self._view(leaves)), simhash(self._view(dict(leaves))))

    def test_near_duplicate_views_are_more_similar_than_unrelated_ones(self):
        base = {f"src/f{i}.py": f"{i:040x}" for i in range(500)}
        near = dict(base)
        for i in range(0, 40):  # 8% of files changed
            near[f"src/f{i}.py"] = f"{i + 10_000:040x}"
        unrelated = {f"lib/g{i}.rs": f"{i + 99_999:040x}" for i in range(500)}

        near_similarity = simhash_similarity(simhash(self._view(base)), simhash(self._view(near)))
        unrelated_similarity = simhash_similarity(
            simhash(self._view(base)), simhash(self._view(unrelated))
        )

        self.assertGreater(near_similarity, 0.8)
        self.assertLess(unrelated_similarity, 0.7)
        self.assertGreater(near_similarity, unrelated_similarity)


if __name__ == "__main__":
    unittest.main()
