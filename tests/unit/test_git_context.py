import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from odessus.git_context import (
    GitContextError,
    PullRequestRef,
    fetch_pull_request,
    inspect_git,
    parse_pull_request,
    resolve_stack,
)

ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, env=ENV, check=True, capture_output=True, text=True
    ).stdout.strip()


def make_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    return repo


class InspectGitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_non_repository_returns_none(self):
        plain = self.root / "plain"
        plain.mkdir()
        self.assertIsNone(inspect_git(plain))

    def test_feature_branch_records_base_and_merge_base(self):
        repo = make_repo(self.root)
        base_commit = git(repo, "rev-parse", "HEAD")
        git(repo, "checkout", "-q", "-b", "feature")
        (repo / "b.txt").write_text("b\n")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "feature work")

        context = inspect_git(repo)

        self.assertEqual(context.head_branch, "feature")
        self.assertEqual(context.head_commit, git(repo, "rev-parse", "HEAD"))
        self.assertEqual(context.base_ref, "main")
        self.assertEqual(context.base_commit, base_commit)
        self.assertEqual(context.merge_base, base_commit)
        self.assertFalse(context.dirty)

    def test_explicit_base_ref_wins(self):
        repo = make_repo(self.root)
        git(repo, "branch", "release")
        context = inspect_git(repo, base_ref="release")
        self.assertEqual(context.base_ref, "release")

    def test_dirty_working_tree_is_reported(self):
        repo = make_repo(self.root)
        (repo / "a.txt").write_text("changed\n")
        self.assertTrue(inspect_git(repo).dirty)

    def test_detached_head_has_no_branch(self):
        repo = make_repo(self.root)
        git(repo, "checkout", "-q", "--detach")
        self.assertIsNone(inspect_git(repo).head_branch)

    def test_option_like_base_ref_is_rejected(self):
        repo = make_repo(self.root)
        for bad in ("--output=/tmp/x", "-q", "a b", ""):
            with self.assertRaises(GitContextError):
                inspect_git(repo, base_ref=bad)

    def test_repository_config_cannot_execute_commands(self):
        repo = make_repo(self.root)
        marker = self.root / "executed"
        hook = self.root / "fsmonitor.sh"
        hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
        hook.chmod(hook.stat().st_mode | stat.S_IXUSR)
        git(repo, "config", "core.fsmonitor", str(hook))
        (repo / "dirty.txt").write_text("x\n")

        inspect_git(repo)

        self.assertFalse(marker.exists())

    def test_document_never_contains_remote_urls(self):
        repo = make_repo(self.root)
        git(repo, "remote", "add", "origin", "https://user:token@example.invalid/x.git")
        document = json.dumps(inspect_git(repo).document())
        self.assertNotIn("token", document)
        self.assertNotIn("example.invalid", document)


class PullRequestTests(unittest.TestCase):
    PR = {
        "number": 12,
        "url": "https://github.com/o/r/pull/12",
        "headRefName": "feature-b",
        "baseRefName": "feature-a",
        "state": "OPEN",
        "isDraft": False,
    }

    def test_parse_valid_pull_request(self):
        pr = parse_pull_request(json.dumps(self.PR))
        self.assertEqual(pr.number, 12)
        self.assertEqual(pr.head_ref, "feature-b")
        self.assertEqual(pr.base_ref, "feature-a")

    def test_parse_rejects_malformed_or_hostile_payloads(self):
        self.assertIsNone(parse_pull_request("not json"))
        self.assertIsNone(parse_pull_request("[]"))
        self.assertIsNone(parse_pull_request(json.dumps({**self.PR, "number": "12"})))
        self.assertIsNone(parse_pull_request(json.dumps({**self.PR, "baseRefName": "-x"})))
        self.assertIsNone(parse_pull_request(json.dumps({**self.PR, "url": "javascript:1"})))

    def test_stack_orders_bottom_to_top_and_names_trunk(self):
        top = PullRequestRef(3, "https://github.com/o/r/pull/3", "c", "b", "OPEN", False)
        mid = PullRequestRef(2, "https://github.com/o/r/pull/2", "b", "a", "OPEN", False)
        low = PullRequestRef(1, "https://github.com/o/r/pull/1", "a", "main", "OPEN", False)
        stack = resolve_stack(top, [low, mid, top])
        self.assertEqual([pr.number for pr in stack.layers], [1, 2, 3])
        self.assertEqual(stack.trunk, "main")

    def test_stack_terminates_on_cycles(self):
        a = PullRequestRef(1, "https://github.com/o/r/pull/1", "a", "b", "OPEN", False)
        b = PullRequestRef(2, "https://github.com/o/r/pull/2", "b", "a", "OPEN", False)
        stack = resolve_stack(a, [a, b])
        self.assertLessEqual(len(stack.layers), 2)

    def test_fetch_uses_gh_without_prompts_and_tolerates_failure(self):
        calls = []

        def ok(argv, cwd, env, timeout):
            calls.append((argv, env))
            return subprocess.CompletedProcess(argv, 0, json.dumps(PullRequestTests.PR), "")

        pr = fetch_pull_request(Path("/tmp"), runner=ok)
        self.assertEqual(pr.number, 12)
        self.assertEqual(calls[0][0][:3], ["gh", "pr", "view"])
        self.assertEqual(calls[0][1].get("GH_PROMPT_DISABLED"), "1")

        def missing(argv, cwd, env, timeout):
            raise FileNotFoundError("gh")

        self.assertIsNone(fetch_pull_request(Path("/tmp"), runner=missing))

        def unauthenticated(argv, cwd, env, timeout):
            return subprocess.CompletedProcess(argv, 1, "", "not logged in")

        self.assertIsNone(fetch_pull_request(Path("/tmp"), runner=unauthenticated))


if __name__ == "__main__":
    unittest.main()
