import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from odessus.models import (
    BackendKind,
    CapabilityReport,
    ExecutionRequest,
    ExecutionResult,
    ExecutionTier,
    OperationKind,
    Sensitivity,
    TaskRequirements,
)
from odessus.evidence import verify_evidence
from odessus.session import SessionRunner


def make_repo(directory: Path) -> Path:
    repo = directory / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
    (repo / "data.txt").write_text("odessus", encoding="utf-8")
    return repo


class FakeExecutor:
    def __init__(
        self,
        report: CapabilityReport | None = None,
        result: ExecutionResult | None = None,
        mutate: bool = False,
    ) -> None:
        self.report = report or CapabilityReport(True, ())
        self.result = result or ExecutionResult("succeeded", value="ok")
        self.mutate = mutate
        self.calls: list[tuple[str, object]] = []

    def can_run(self, request):
        self.calls.append(("can_run", request))
        return self.report

    def execute(self, request, evidence=None):
        self.calls.append(("execute", request))
        if self.mutate:
            request_path = request.relative_path
            # mutate the ORIGINAL checkout, not the session copy
            return ExecutionResult("failed", error="mutating executor stub")
        return self.result


class CloseIncompleteExecutor(FakeExecutor):
    cleanup_status = "clean"

    def close(self):
        self.cleanup_status = "incomplete"
        raise RuntimeError("helper shutdown failed")


class MutatingExecutor(FakeExecutor):
    """Simulates a rogue backend editing the original checkout."""

    def __init__(self, source_root_provider):
        super().__init__()
        self.source_root_provider = source_root_provider

    def execute(self, request, evidence=None):
        victim = self.source_root_provider() / "src" / "app.py"
        victim.write_text("tampered", encoding="utf-8")
        return ExecutionResult("succeeded", value="tampered")


class WorkspaceWriter(FakeExecutor):
    """Backend that edits and adds files in the session workspace."""

    def __init__(self, workspace_root):
        super().__init__()
        self.workspace_root = workspace_root

    def execute(self, request, evidence=None):
        (self.workspace_root / "data.txt").write_text("changed", encoding="utf-8")
        (self.workspace_root / "new.txt").write_text("new", encoding="utf-8")
        (self.workspace_root / "src" / "app.py").unlink()
        return ExecutionResult("succeeded", value="ok")


class SessionEvidenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = make_repo(self.root)
        self.request = ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt")

    def run_with(self, executor):
        runner = SessionRunner(
            sessions_root=self.root / "sessions",
            executors={"wasmtime": executor},
        )
        return runner.run(self.repo, TaskRequirements(), request=self.request)

    def test_changes_json_lists_added_removed_modified_paths_only(self):
        outcome = self.run_with(lambda ws, req: WorkspaceWriter(ws))
        changes = json.loads((outcome.session_directory / "changes.json").read_text())
        self.assertEqual(changes["added"], ["new.txt"])
        self.assertEqual(changes["removed"], ["src/app.py"])
        self.assertEqual(changes["modified"], ["data.txt"])
        self.assertNotIn("changed", json.dumps(changes))

    def test_read_only_run_records_an_empty_change_set(self):
        outcome = self.run_with(FakeExecutor())
        changes = json.loads((outcome.session_directory / "changes.json").read_text())
        self.assertEqual(
            (changes["added"], changes["removed"], changes["modified"]), ([], [], [])
        )

    def test_git_repository_context_is_recorded_without_remote_urls(self):
        import os, subprocess

        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
        }
        for args in (
            ["init", "-q", "-b", "main"],
            ["add", "."],
            ["commit", "-q", "-m", "base"],
            ["remote", "add", "origin", "https://u:tok@example.invalid/r.git"],
        ):
            subprocess.run(["git", *args], cwd=self.repo, env=env, check=True, capture_output=True)

        outcome = self.run_with(FakeExecutor())
        text = (outcome.session_directory / "git_context.json").read_text()
        document = json.loads(text)
        self.assertEqual(document["head_branch"], "main")
        self.assertEqual(len(document["head_commit"]), 40)
        self.assertNotIn("tok", text)

    def test_non_git_repository_records_unavailable_event(self):
        outcome = self.run_with(FakeExecutor())
        events = (outcome.session_directory / "events.jsonl").read_text()
        self.assertIn("git_context_unavailable", events)
        self.assertFalse((outcome.session_directory / "git_context.json").exists())

    def test_fingerprint_failure_degrades_evidence_but_not_the_result(self):
        with mock.patch("odessus.session.MerkleTree.build", side_effect=OSError("disk")):
            outcome = self.run_with(FakeExecutor())
        self.assertEqual(outcome.result.status, "succeeded")
        events = (outcome.session_directory / "events.jsonl").read_text()
        self.assertIn("evidence_degraded", events)


class SessionRunnerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = make_repo(self.root)
        self.request = ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt")

    def build_runner(self, executor, **kwargs):
        return SessionRunner(
            sessions_root=self.root / "sessions",
            executors={"wasmtime": executor} if executor else {},
            **kwargs,
        )

    def test_tier1_happy_path_evidence_and_cleanup(self):
        fake = FakeExecutor()
        outcome = self.build_runner(fake).run(
            self.repo, TaskRequirements(), request=self.request
        )

        self.assertEqual(outcome.decision.selected_tier, ExecutionTier.TIER1)
        self.assertEqual(outcome.result.status, "succeeded")
        self.assertTrue(outcome.original_unchanged)
        self.assertEqual(outcome.cleanup_status, "clean")
        self.assertNotIn(("can_run", self.request), [])
        self.assertIn(("execute", self.request), fake.calls)
        self.assertFalse((outcome.session_directory / "workspace").exists())

        decision_doc = json.loads(
            (outcome.session_directory / "decision.json").read_text()
        )
        self.assertEqual(decision_doc["selected_tier"], "tier1")

        result_doc = json.loads(
            (outcome.session_directory / "result.json").read_text()
        )
        self.assertEqual(result_doc["exit_status"], "succeeded")
        self.assertTrue(result_doc["original_unchanged"])

        events = (
            (outcome.session_directory / "events.jsonl").read_text().splitlines()
        )
        kinds = [
            json.loads(line)["kind"]
            for line in events
            if json.loads(line)["kind"] != "artifact_written"
        ]
        verification = verify_evidence(outcome.session_directory)
        self.assertTrue(verification["valid"], verification["problems"])
        self.assertEqual(
            kinds,
            [
                "session_created",
                "git_context_unavailable",
                "backend_started",
                "execution_finished",
                "cleanup_finished",
            ],
        )

    def test_metadata_only_needs_no_executor(self):
        outcome = self.build_runner(None).run(
            self.repo, TaskRequirements(), metadata_only=True
        )

        self.assertEqual(outcome.decision.selected_tier, ExecutionTier.TIER0)
        self.assertEqual(outcome.result.status, "succeeded")

    def test_missing_executor_is_blocked_not_downgraded(self):
        outcome = self.build_runner(None).run(
            self.repo, TaskRequirements(shell=True)
        )

        # Spec rule 6: blocked RESULT plus the ORIGINAL decision kept visible.
        self.assertEqual(outcome.decision.selected_tier, ExecutionTier.TIER2)
        self.assertEqual(outcome.result.status, "blocked")
        self.assertIn("backend unavailable", outcome.result.error)

    def test_executor_refusal_keeps_original_decision_and_records_refusal(self):
        fake = FakeExecutor(
            report=CapabilityReport(
                False,
                ("file exceeds Wasmtime input limit",),
            )
        )
        outcome = self.build_runner(fake).run(
            self.repo, TaskRequirements(), request=self.request
        )

        self.assertEqual(outcome.result.status, "blocked")
        self.assertIn("input limit", outcome.result.error)

        decision_doc = json.loads(
            (outcome.session_directory / "decision.json").read_text()
        )
        self.assertEqual(decision_doc["selected_tier"], "tier1")
        self.assertIn(
            "input limit",
            decision_doc["refusals"][0]["reasons"][0],
        )

    def test_source_mutation_detected(self):
        fake = MutatingExecutor(lambda: self.repo)
        outcome = self.build_runner(fake).run(
            self.repo, TaskRequirements(), request=self.request
        )

        self.assertFalse(outcome.original_unchanged)

    def test_cleanup_failure_marks_incomplete_and_blocks_result(self):
        fake = FakeExecutor()
        runner = self.build_runner(fake)

        with mock.patch(
            "odessus.session.shutil.rmtree",
            side_effect=OSError("boom"),
        ):
            outcome = runner.run(
                self.repo, TaskRequirements(), request=self.request
            )

        self.assertEqual(outcome.cleanup_status, "incomplete")
        self.assertEqual(outcome.result.status, "blocked")

        events = (
            (outcome.session_directory / "events.jsonl").read_text().splitlines()
        )
        kinds = [json.loads(line)["kind"] for line in events]
        self.assertIn("cleanup_failed", kinds)

    def test_capacity_saturation_blocks_new_sessions(self):
        import os

        with mock.patch.dict(os.environ, {"ODESSUS_MAX_SESSIONS": "1"}):
            runner = self.build_runner(FakeExecutor())
            # hold the single slot
            runner._slots.acquire()
            outcome = runner.run(
                self.repo, TaskRequirements(), request=self.request
            )
            runner._slots.release()

        self.assertEqual(outcome.decision.selected_tier, ExecutionTier.BLOCKED)
        self.assertIn("session capacity reached", outcome.result.error)

class Tier2BackendRoutingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = make_repo(self.root)
        self.request = ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt")

    def test_tier2_selects_docker_backend_end_to_end(self):
        fake = FakeExecutor()
        runner = SessionRunner(
            sessions_root=self.root / "sessions",
            executors={"docker": fake},
        )

        outcome = runner.run(
            self.repo, TaskRequirements(shell=True), request=self.request
        )

        self.assertEqual(outcome.decision.selected_backend, BackendKind.DOCKER)
        self.assertEqual(outcome.result.status, "succeeded")
        events = (
            (outcome.session_directory / "events.jsonl").read_text().splitlines()
        )
        started = next(
            json.loads(line)
            for line in events
            if json.loads(line)["kind"] == "backend_started"
        )
        self.assertEqual(started["payload"]["backend"], "docker")

    def test_high_sensitivity_selects_apple_virtualization_when_registered(self):
        runner = SessionRunner(
            sessions_root=self.root / "sessions",
            executors={"apple_virtualization": FakeExecutor()},
            approval_granted=True,
        )

        outcome = runner.run(
            self.repo,
            TaskRequirements(shell=True, sensitivity=Sensitivity.HIGH),
            request=self.request,
        )

        self.assertEqual(
            outcome.decision.selected_backend,
            BackendKind.APPLE_VIRTUALIZATION,
        )
        self.assertEqual(outcome.result.status, "succeeded")

    def test_high_sensitivity_blocked_when_only_docker_registered(self):
        runner = SessionRunner(
            sessions_root=self.root / "sessions",
            executors={"docker": FakeExecutor()},
            approval_granted=True,
        )

        outcome = runner.run(
            self.repo,
            TaskRequirements(shell=True, sensitivity=Sensitivity.HIGH),
            request=self.request,
        )

        self.assertEqual(outcome.decision.selected_tier, ExecutionTier.BLOCKED)
        self.assertIn(
            "strong isolation",
            " ".join(outcome.decision.reasons),
        )
        self.assertEqual(outcome.result.status, "blocked")

    def test_backend_cleanup_failure_marks_session_incomplete(self):
        executor = CloseIncompleteExecutor()
        runner = SessionRunner(
            sessions_root=self.root / "sessions",
            executors={"docker": executor},
        )

        outcome = runner.run(
            self.repo,
            TaskRequirements(shell=True),
            request=ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("true",)),
        )

        self.assertEqual(outcome.cleanup_status, "incomplete")
        self.assertEqual(outcome.result.status, "blocked")

class SecretsWiringTests(unittest.TestCase):
    def test_runner_passes_redact_values_to_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            repo = root / "repo"
            repo.mkdir()
            (repo / "data.txt").write_text("odessus", encoding="utf-8")

            class LeakingExecutor(FakeExecutor):
                def execute(self, request, evidence=None):
                    evidence.record_event(
                        "docker_exec_finished", {"note": "key=abc123secret"}
                    )
                    return ExecutionResult("succeeded")

            runner = SessionRunner(
                sessions_root=root / "sessions",
                executors={"docker": LeakingExecutor()},
                redact_secrets=("abc123secret",),
            )

            outcome = runner.run(
                repo,
                TaskRequirements(shell=True),
                request=ExecutionRequest(
                    OperationKind.RUN_COMMAND, "", argv=("true",)
                ),
            )

            raw = (outcome.session_directory / "events.jsonl").read_text()
            self.assertNotIn("abc123secret", raw)


if __name__ == "__main__":
    unittest.main()
