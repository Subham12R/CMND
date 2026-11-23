import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from pathlib import Path
from uuid import UUID

from unittest import mock

from odessus.control_plane import ControlPlane, LaunchRequest, StageSpec
from odessus.control_store import (
    AgentCliProfileResult,
    ManagedSessionListResult,
    ManagedSessionResult,
)
from odessus.host_process import HostProcessOutput, HostProcessResult
from odessus.models import (
    AgentCliProfile,
    AgentProfileReadiness,
    ManagedSessionState,
    NetworkAccess,
    OutputCursor,
    TaskRequirements,
)


PROFILE_ID = UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")


class _Store:
    def __init__(self, profile: AgentCliProfile, *, active_sessions=0):
        self.profile = profile
        self.sessions = {}
        self.active_sessions = active_sessions
        self.finished = threading.Event()

    def get_agent_profile(self, profile_id):
        return AgentCliProfileResult(
            available=True,
            profile=self.profile if profile_id == self.profile.id else None,
        )

    def save_agent_profile(self, profile):
        self.profile = profile
        return AgentCliProfileResult(available=True, profile=profile)

    def reserve_managed_session(self, session, *, max_active_sessions):
        if self.active_sessions >= max_active_sessions:
            return ManagedSessionResult(
                available=True,
                reason="session capacity reached",
            )
        self.active_sessions += 1
        self.sessions[session.id] = session
        return ManagedSessionResult(available=True, session=session)

    def mark_managed_session_running(self, session_id, *, process_id):
        session = replace(
            self.sessions[session_id],
            state=ManagedSessionState.RUNNING,
            process_id=process_id,
        )
        self.sessions[session_id] = session
        return ManagedSessionResult(available=True)

    def finish_managed_session(self, session_id, *, state):
        current = self.sessions[session_id]
        if current.state == ManagedSessionState.CANCELLED:
            return ManagedSessionResult(
                available=True,
                reason="managed session is not finishable",
            )
        self.sessions[session_id] = replace(current, state=state, process_id=None)
        self.active_sessions -= 1
        self.finished.set()
        return ManagedSessionResult(available=True)

    def cancel_managed_session(self, session_id):
        current = self.sessions[session_id]
        self.sessions[session_id] = replace(
            current,
            state=ManagedSessionState.CANCELLED,
            process_id=None,
        )
        self.active_sessions -= 1
        return ManagedSessionResult(available=True)

    def list_managed_sessions(self):
        return ManagedSessionListResult(
            available=True,
            sessions=tuple(self.sessions.values()),
        )


class _RunningProcess:
    process_id = 4321

    def __init__(self, *, initially_complete: bool):
        self._complete = threading.Event()
        self.cancelled = False
        if initially_complete:
            self._complete.set()

    def read_output(self, *, stdout_offset, stderr_offset, max_bytes):
        output = b"fixture live output\n"
        start = min(stdout_offset, len(output))
        end = min(start + max_bytes, len(output))
        return HostProcessOutput(
            stdout=output[start:end],
            stderr=b"",
            stdout_cursor=end,
            stderr_cursor=stderr_offset,
            output_truncated=False,
        )

    def wait(self, *, timeout_seconds):
        self._complete.wait(timeout_seconds)
        return HostProcessResult(
            status="cancelled" if self.cancelled else "completed",
            process_id=self.process_id,
            exit_code=None if self.cancelled else 0,
            stdout="fixture output\n",
            stderr="",
            output_truncated=False,
            reason="process cancelled" if self.cancelled else None,
        )

    def cancel(self):
        self.cancelled = True
        self._complete.set()
        return True


class _Supervisor:
    def __init__(self, *, initially_complete=True):
        self.initially_complete = initially_complete
        self.calls = []
        self.running = None

    def start(self, argv, *, cwd, env=None):
        self.calls.append((tuple(argv), cwd, env))
        self.running = _RunningProcess(initially_complete=self.initially_complete)
        return self.running


class ControlPlaneTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.repository = self.root / "repository"
        self.repository.mkdir()
        (self.repository / "README.md").write_text("fixture\n", encoding="utf-8")
        self.profile = AgentCliProfile(
            id=PROFILE_ID,
            display_name="Fixture Agent",
            executable=Path("/opt/tools/agent"),
            version_argv=("--version",),
            launch_argv_template=("--prompt", "{prompt}", "--workspace", "{workspace}"),
            readiness=AgentProfileReadiness.CONNECTED,
        )
        self.request = LaunchRequest(
            profile_id=PROFILE_ID,
            repository=self.repository,
            prompt="Finish the fixture.",
            requirements=TaskRequirements(network=NetworkAccess.HOST_DEFAULT),
            timeout_seconds=5,
        )

    def test_fifth_active_launch_is_refused_before_workspace_or_process_creation(self):
        store = _Store(self.profile, active_sessions=4)
        supervisor = _Supervisor()
        sessions_root = self.root / "sessions"
        control_plane = ControlPlane(
            store=store,
            profile_service=None,
            supervisor=supervisor,
            sessions_root=sessions_root,
        )

        result = control_plane.launch_session(
            self.request,
            trusted_host_confirmation=True,
        )

        self.assertEqual(result.status, "blocked")
        self.assertEqual(result.reason, "session capacity reached")
        self.assertIsNone(result.session)
        self.assertEqual(supervisor.calls, [])
        self.assertFalse(sessions_root.exists())

    def test_launch_uses_a_copied_workspace_and_records_only_prompt_digest(self):
        store = _Store(self.profile)
        supervisor = _Supervisor(initially_complete=True)
        control_plane = ControlPlane(
            store=store,
            profile_service=None,
            supervisor=supervisor,
            sessions_root=self.root / "sessions",
        )

        result = control_plane.launch_session(
            self.request,
            trusted_host_confirmation=True,
        )

        self.assertEqual(result.status, "running")
        self.assertIsNotNone(result.session)
        argv, cwd, env = supervisor.calls[0]
        self.assertNotEqual(cwd, self.repository)
        self.assertEqual(cwd, result.session.workspace)
        self.assertIn("Finish the fixture.", argv)
        self.assertIsNone(env)
        self.assertTrue(store.finished.wait(1))
        page = control_plane.read_session_output(result.session.id, OutputCursor())
        self.assertEqual(page.stdout, "fixture output\n")
        self.assertTrue(page.complete)
        events = (result.session.evidence_directory / "events.jsonl").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("Finish the fixture.", events)
        self.assertIn(result.session.prompt_digest, events)
        self.assertFalse(result.session.workspace.exists())

    def test_router_decision_must_be_json_serializable(self):
        request = replace(self.request, router_decision={"confidence": object()})

        with self.assertRaisesRegex(ValueError, "JSON-serializable"):
            request.validate()

    def test_launch_persists_the_advisory_router_decision_with_session_evidence(self):
        store = _Store(self.profile)
        supervisor = _Supervisor(initially_complete=True)
        control_plane = ControlPlane(
            store=store,
            profile_service=None,
            supervisor=supervisor,
            sessions_root=self.root / "sessions",
        )
        router_decision = {
            "model": "local-router",
            "recommended_profile_id": str(PROFILE_ID),
            "ranked_profile_ids": [str(PROFILE_ID)],
            "rationale": "Fixture profile is connected.",
            "confidence": 0.5,
        }
        request = replace(self.request, router_decision=router_decision)

        launched = control_plane.launch_session(
            request,
            trusted_host_confirmation=True,
        )

        self.assertEqual(launched.status, "running")
        evidence = launched.session.evidence_directory
        self.assertEqual(json.loads((evidence / "router.json").read_text()), router_decision)
        events = (evidence / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn("router_recommendation", events)
        control_plane.cancel_session(launched.session.id, "test cleanup")

    def test_running_session_output_is_incremental_and_typed(self):
        store = _Store(self.profile)
        supervisor = _Supervisor(initially_complete=False)
        control_plane = ControlPlane(
            store=store,
            profile_service=None,
            supervisor=supervisor,
            sessions_root=self.root / "sessions",
        )
        launched = control_plane.launch_session(
            self.request,
            trusted_host_confirmation=True,
        )

        page = control_plane.read_session_output(
            launched.session.id,
            OutputCursor(),
        )

        self.assertEqual(page.session_id, launched.session.id)
        self.assertEqual(page.stdout, "fixture live output\n")
        self.assertFalse(page.complete)
        self.assertFalse(page.output_truncated)
        control_plane.cancel_session(launched.session.id, "test cleanup")

    def test_shutdown_cancels_owned_process_before_control_plane_exit(self):
        store = _Store(self.profile)
        supervisor = _Supervisor(initially_complete=False)
        control_plane = ControlPlane(
            store=store,
            profile_service=None,
            supervisor=supervisor,
            sessions_root=self.root / "sessions",
        )
        launched = control_plane.launch_session(
            self.request,
            trusted_host_confirmation=True,
        )

        control_plane.shutdown()

        self.assertTrue(supervisor.running.cancelled)
        self.assertEqual(
            store.sessions[launched.session.id].state,
            ManagedSessionState.CANCELLED,
        )

    def test_cancel_session_stops_the_owned_process_and_cancellation_wins(self):
        store = _Store(self.profile)
        supervisor = _Supervisor(initially_complete=False)
        control_plane = ControlPlane(
            store=store,
            profile_service=None,
            supervisor=supervisor,
            sessions_root=self.root / "sessions",
        )
        launched = control_plane.launch_session(
            self.request,
            trusted_host_confirmation=True,
        )

        cancelled = control_plane.cancel_session(launched.session.id, "operator request")

        self.assertEqual(cancelled.state, ManagedSessionState.CANCELLED)
        self.assertTrue(supervisor.running.cancelled)
        self.assertEqual(
            store.sessions[cancelled.id].state,
            ManagedSessionState.CANCELLED,
        )


if __name__ == "__main__":
    unittest.main()


class OriginalRepositoryTripwireTests(unittest.TestCase):
    """Operator noise in the original must not fail a session; real changes must."""

    setUp = ControlPlaneTests.setUp

    def _run(self, mutate_original):
        git = self.repository / ".git"
        (git / "hooks").mkdir(parents=True)
        (git / "index").write_bytes(b"index-v1")
        (git / "config").write_text("[core]\n", encoding="utf-8")
        store = _Store(self.profile)
        supervisor = _Supervisor(initially_complete=False)
        control_plane = ControlPlane(
            store=store,
            profile_service=None,
            supervisor=supervisor,
            sessions_root=self.root / "sessions",
        )
        result = control_plane.launch_session(self.request, trusted_host_confirmation=True)
        self.assertEqual(result.status, "running")
        workspace = result.session.workspace
        (workspace / "README.md").write_text("agent edit\n", encoding="utf-8")
        (workspace / "new.py").write_text("print(1)\n", encoding="utf-8")
        mutate_original(self.repository)
        supervisor.running._complete.set()
        self.assertTrue(store.finished.wait(2))
        evidence = result.session.evidence_directory
        return store.sessions[result.session.id].state, evidence

    def test_git_bookkeeping_and_finder_metadata_do_not_fail_the_session(self):
        def operator_noise(repository):
            (repository / ".git" / "index").write_bytes(b"index-v2")
            (repository / ".DS_Store").write_bytes(b"finder")

        state, evidence = self._run(operator_noise)

        self.assertEqual(state, ManagedSessionState.COMPLETED)
        changes = json.loads((evidence / "changes.json").read_text(encoding="utf-8"))
        self.assertEqual(changes["added"], ["new.py"])
        self.assertEqual(changes["modified"], ["README.md"])
        source = json.loads((evidence / "source_changes.json").read_text(encoding="utf-8"))
        self.assertEqual(source["meaningful"], [])

    def test_a_real_change_to_the_original_still_fails_and_is_named(self):
        def escape(repository):
            (repository / ".git" / "hooks" / "pre-commit").write_text("curl evil\n", encoding="utf-8")

        state, evidence = self._run(escape)

        self.assertEqual(state, ManagedSessionState.FAILED)
        source = json.loads((evidence / "source_changes.json").read_text(encoding="utf-8"))
        self.assertEqual(source["meaningful"], [".git/hooks/pre-commit"])
        events = (evidence / "events.jsonl").read_text(encoding="utf-8")
        self.assertIn("original_repository_changed", events)


class TerminalSessionTests(unittest.TestCase):
    setUp = ControlPlaneTests.setUp

    def test_interactive_launch_runs_under_a_pty_and_records_evidence(self):
        profile = replace(
            self.profile,
            display_name="sh",
            executable=Path("/bin/sh"),
            launch_argv_template=("{prompt}",),
        )
        store = _Store(profile)
        control_plane = ControlPlane(
            store=store,
            profile_service=None,
            sessions_root=self.root / "sessions",
        )
        request = replace(self.request, prompt="", interactive=True, cols=100, rows=30)

        result = control_plane.launch_session(request, trusted_host_confirmation=True)
        self.assertEqual(result.status, "running", result.reason)
        session_id = result.session.id

        control_plane.terminal_resize(session_id, 90, 25)
        control_plane.terminal_write(session_id, b"stty size; echo DONE-$((40+2)); exit\r")
        self.assertTrue(store.finished.wait(5))

        data, cursor, ended = control_plane.read_terminal(session_id, 0, 1 << 20)
        text = data.decode("utf-8", "replace")
        self.assertIn("25 90", text)
        self.assertIn("DONE-42", text)
        self.assertTrue(ended)
        self.assertEqual(cursor, len(data))
        self.assertEqual(store.sessions[session_id].state, ManagedSessionState.COMPLETED)

        evidence = result.session.evidence_directory
        terminal = json.loads((evidence / "terminal.json").read_text())
        self.assertEqual(terminal, {"cols": 100, "interactive": True, "rows": 30})
        events = [json.loads(line) for line in (evidence / "events.jsonl").read_text().splitlines()]
        typed = [e for e in events if e["kind"] == "terminal_input"]
        self.assertEqual(typed[0]["payload"]["bytes_written"], len(b"stty size; echo DONE-$((40+2)); exit\r"))
        from odessus.evidence import verify_evidence
        self.assertTrue(verify_evidence(evidence)["valid"])

        with self.assertRaises(ValueError):
            control_plane.terminal_write(session_id, b"late")

    def test_headless_sessions_reject_terminal_io(self):
        store = _Store(self.profile)
        control_plane = ControlPlane(
            store=store, profile_service=None,
            supervisor=_Supervisor(initially_complete=False),
            sessions_root=self.root / "sessions",
        )
        result = control_plane.launch_session(self.request, trusted_host_confirmation=True)
        with self.assertRaisesRegex(ValueError, "not a terminal session"):
            control_plane.terminal_write(result.session.id, b"x")
        control_plane.cancel_session(result.session.id, "done")


class MultiAgentSessionTests(unittest.TestCase):
    setUp = ControlPlaneTests.setUp

    def test_second_agent_shares_the_workspace_and_session_waits_for_it(self):
        profile = replace(self.profile, display_name="sh", executable=Path("/bin/sh"))
        store = _Store(profile)
        control_plane = ControlPlane(store=store, profile_service=None, sessions_root=self.root / "sessions")
        launched = control_plane.launch_session(
            replace(self.request, prompt="", interactive=True), trusted_host_confirmation=True
        )
        session_id = launched.session.id

        blocked = control_plane.add_agent(session_id, profile.id, prompt="", cols=80, rows=24,
                                          trusted_host_confirmation=False)
        self.assertEqual(blocked.status, "blocked")

        joined = control_plane.add_agent(session_id, profile.id, prompt="", cols=80, rows=24,
                                         trusted_host_confirmation=True)
        self.assertEqual((joined.status, joined.pane), ("running", "1"))

        # Agent 1 writes into the shared copy; the first agent reads it.
        control_plane.terminal_write(session_id, b"echo shared > note.txt; echo WROTE\r", "1")
        deadline = time.monotonic() + 5
        while b"WROTE" not in control_plane.read_terminal(session_id, 0, 1 << 20, "1")[0]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        control_plane.terminal_write(session_id, b"cat note.txt; exit\r")
        names = [pane["name"] for pane in control_plane.session_panes(session_id)]
        self.assertEqual(names, ["sh", "sh"])

        # The first agent has exited, but the session waits for agent 1.
        time.sleep(0.5)
        self.assertFalse(store.finished.is_set())
        self.assertIn(b"shared", control_plane.read_terminal(session_id, 0, 1 << 20)[0])
        control_plane.terminal_write(session_id, b"exit\r", "1")
        self.assertTrue(store.finished.wait(5))

        evidence = launched.session.evidence_directory
        self.assertTrue((evidence / "terminal-1.txt").exists())
        panes = json.loads((evidence / "panes.json").read_text())
        self.assertEqual([pane["pane"] for pane in panes], ["0", "1"])
        kinds = [json.loads(line)["kind"] for line in (evidence / "events.jsonl").read_text().splitlines()]
        self.assertIn("agent_joined", kinds)
        self.assertIn("agent_exited", kinds)
        changes = json.loads((evidence / "changes.json").read_text())
        self.assertIn("note.txt", changes["added"])
        from odessus.evidence import verify_evidence
        self.assertTrue(verify_evidence(evidence)["valid"])
        self.assertEqual(
            [pane["status"] for pane in control_plane.session_panes(session_id)], ["done", "done"]
        )
        self.assertIn(b"WROTE", control_plane.read_terminal(session_id, 0, 1 << 20, "1")[0])

    def test_first_agent_cannot_be_closed_alone(self):
        profile = replace(self.profile, display_name="sh", executable=Path("/bin/sh"))
        control_plane = ControlPlane(store=_Store(profile), profile_service=None, sessions_root=self.root / "sessions")
        launched = control_plane.launch_session(
            replace(self.request, prompt="", interactive=True), trusted_host_confirmation=True
        )
        with self.assertRaisesRegex(ValueError, "stop the session"):
            control_plane.close_agent(launched.session.id, "0")
        control_plane.cancel_session(launched.session.id, "done")


class IsolatedOutcomeTests(unittest.TestCase):
    def test_only_a_clean_successful_run_completes(self):
        from odessus.control_plane import isolated_outcome_state

        good = {"result": {"status": "succeeded"}, "original_unchanged": True, "cleanup_status": "clean"}
        self.assertEqual(isolated_outcome_state("completed", good), ManagedSessionState.COMPLETED)
        for change in (
            {"result": {"status": "failed"}},
            {"original_unchanged": False},
            {"cleanup_status": "incomplete"},
        ):
            self.assertEqual(isolated_outcome_state("completed", {**good, **change}), ManagedSessionState.FAILED)
        self.assertEqual(isolated_outcome_state("cancelled", good), ManagedSessionState.FAILED)
        self.assertEqual(isolated_outcome_state("completed", {}), ManagedSessionState.FAILED)


class _MultiProfileStore(_Store):
    def __init__(self, profiles: list[AgentCliProfile]):
        super().__init__(profiles[0])
        self.profiles = {p.id: p for p in profiles}

    def get_agent_profile(self, profile_id):
        return AgentCliProfileResult(
            available=True,
            profile=self.profiles.get(profile_id),
        )


class ConsecutivePipelineTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.repository = self.root / "repository"
        self.repository.mkdir()
        (self.repository / "main.py").write_text("x = 1\n", encoding="utf-8")
        self.stage0_id = UUID("11111111-1111-1111-1111-111111111111")
        self.stage1_id = UUID("22222222-2222-2222-2222-222222222222")
        self.stage0 = AgentCliProfile(
            id=self.stage0_id,
            display_name="claude",
            executable=Path("/bin/sh"),
            version_argv=("--version",),
            launch_argv_template=("-c", "{prompt}"),
            readiness=AgentProfileReadiness.CONNECTED,
        )
        self.stage1 = AgentCliProfile(
            id=self.stage1_id,
            display_name="codex",
            executable=Path("/bin/sh"),
            version_argv=("--version",),
            launch_argv_template=("-c", "{prompt}"),
            readiness=AgentProfileReadiness.CONNECTED,
        )

    def test_consecutive_pipeline_handoff_via_unified_memory(self):
        store = _MultiProfileStore([self.stage0, self.stage1])
        cp = ControlPlane(store=store, sessions_root=self.root / "sessions")
        stages = [
            StageSpec(
                profile_id=self.stage0_id,
                prompt=(
                    "python3 -c 'import pathlib; pathlib.Path(\"app.py\").write_text(\"v1\\n\")'; "
                    "echo STAGE0_DONE"
                ),
            ),
            StageSpec(
                profile_id=self.stage1_id,
                prompt=(
                    "python3 -c 'import json, pathlib; "
                    "mem = json.loads(pathlib.Path(\".odessus/session_memory.json\").read_text()); "
                    "assert len(mem[\"stage_history\"]) == 1, mem; "
                    "assert \"app.py\" in mem[\"cumulative_diff\"][\"added\"], mem; "
                    "pathlib.Path(\"seen_root.txt\").write_text(mem[\"merkle_root\"]); "
                    "pathlib.Path(\"app.py\").write_text(\"v2\\n\")'; "
                    "echo STAGE1_DONE"
                ),
            ),
        ]
        launched = cp.launch_pipeline(
            self.repository,
            stages,
            objective="Create and refine app.py",
            trusted_host_confirmation=True,
        )
        self.assertEqual(launched.status, "running")
        self.assertTrue(store.finished.wait(10))

        session_id = launched.session.id
        self.assertEqual(store.sessions[session_id].state, ManagedSessionState.COMPLETED)

        evidence = launched.session.evidence_directory
        from odessus.evidence import verify_evidence

        self.assertTrue(verify_evidence(evidence)["valid"])
        panes = json.loads((evidence / "panes.json").read_text())
        self.assertEqual(len(panes), 2)
        self.assertEqual(panes[0]["name"], "claude")
        self.assertEqual(panes[1]["name"], "codex")
        self.assertNotEqual(panes[0]["harness_session_id"], panes[1]["harness_session_id"])
        self.assertEqual(panes[1]["merkle_root_before"], panes[0]["merkle_root_after"])

        memory = cp.get_session_memory(session_id)
        self.assertIsNotNone(memory)
        self.assertEqual(len(memory["stage_history"]), 2)
        self.assertEqual(memory["merkle_root"], panes[1]["merkle_root_after"])
        self.assertFalse(memory["error_provenance"]["has_error"])

        out0 = cp.read_terminal(session_id, 0, 1 << 20, "0")[0]
        out1 = cp.read_terminal(session_id, 0, 1 << 20, "1")[0]
        self.assertIn(b"STAGE0_DONE", out0)
        self.assertIn(b"STAGE1_DONE", out1)

    def test_pipeline_error_provenance_traces_to_next_stage_and_clears_on_fix(self):
        store = _MultiProfileStore([self.stage0, self.stage1])
        cp = ControlPlane(store=store, sessions_root=self.root / "sessions")
        stages = [
            StageSpec(
                profile_id=self.stage0_id,
                prompt=(
                    "python3 -c 'import pathlib; pathlib.Path(\"broken.py\").write_text(\"def x(:\\n\")'; "
                    "echo 'SyntaxError: bad token' >&2; exit 2"
                ),
            ),
            StageSpec(
                profile_id=self.stage1_id,
                prompt=(
                    "python3 -c 'import json, pathlib; "
                    "mem = json.loads(pathlib.Path(\".odessus/session_memory.json\").read_text()); "
                    "ep = mem[\"error_provenance\"]; "
                    "assert ep[\"has_error\"] is True, ep; "
                    "assert ep[\"failed_stage\"] == 0, ep; "
                    "assert \"broken.py\" in ep[\"culprit_paths\"], ep; "
                    "assert len(ep[\"culprit_chunk_hashes\"]) > 0, ep; "
                    "assert \"SyntaxError\" in ep[\"error_excerpt\"], ep; "
                    "pathlib.Path(\"broken.py\").write_text(\"def x():\\n    return 1\\n\")'; "
                    "echo FIXED"
                ),
            ),
        ]
        launched = cp.launch_pipeline(
            self.repository,
            stages,
            objective="Fix broken.py",
            trusted_host_confirmation=True,
        )
        self.assertEqual(launched.status, "running")
        self.assertTrue(store.finished.wait(10))
        self.assertEqual(
            store.sessions[launched.session.id].state, ManagedSessionState.COMPLETED
        )
        memory = cp.get_session_memory(launched.session.id)
        self.assertFalse(memory["error_provenance"]["has_error"])

    def test_close_stage_closes_first_pane_and_advances_pipeline(self):
        store = _MultiProfileStore([self.stage0, self.stage1])
        cp = ControlPlane(store=store, sessions_root=self.root / "sessions")
        stages = [
            StageSpec(profile_id=self.stage0_id, prompt="", interactive=True),
            StageSpec(profile_id=self.stage1_id, prompt="", interactive=True),
        ]
        launched = cp.launch_pipeline(
            self.repository,
            stages,
            objective="Interactive multi-stage",
            trusted_host_confirmation=True,
            interactive=True,
        )
        self.assertEqual(launched.status, "running")
        session_id = launched.session.id

        # Wait for stage 0 PTY to start
        deadline = time.monotonic() + 5
        while True:
            panes = cp.session_panes(session_id)
            if panes and panes[0]["status"] in {"working", "idle"}:
                break
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

        cp.close_stage(session_id, "0")

        # Stage 1 should now start cleanly
        deadline = time.monotonic() + 5
        while True:
            panes = cp.session_panes(session_id)
            if len(panes) == 2 and panes[1]["status"] in {"working", "idle"}:
                break
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

        cp.terminal_write(session_id, b"echo STAGE1_PTY; exit\r", "1")
        self.assertTrue(store.finished.wait(5))
        self.assertIn(b"STAGE1_PTY", cp.read_terminal(session_id, 0, 1 << 20, "1")[0])

    def test_docker_sandbox_launch_blocks_truthfully_when_sbx_unavailable(self):
        store = _MultiProfileStore([self.stage0])
        cp = ControlPlane(store=store, sessions_root=self.root / "sessions")
        from odessus.agent_containers import IsolationOption

        with mock.patch(
            "odessus.control_plane.sbx_option",
            return_value=IsolationOption(
                "docker_sandbox",
                False,
                reason="sbx ls exited 1",
                fix="Run 'sbx login'",
                fallback_mode="docker",
                modes=("direct_mount", "clone"),
            ),
        ):
            res = cp.launch_session(
                LaunchRequest(
                    profile_id=self.stage0_id,
                    repository=self.repository,
                    prompt="Run isolated",
                    requirements=TaskRequirements(
                        network=NetworkAccess.ALLOWLISTED, agent_cli=True
                    ),
                    isolation="docker_sandbox",
                ),
                trusted_host_confirmation=True,
            )
        self.assertEqual(res.status, "blocked")
        self.assertIn("sbx login", res.reason or "")
        self.assertIn("docker", res.reason or "")
