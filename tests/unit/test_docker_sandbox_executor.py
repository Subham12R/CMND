import hashlib
import subprocess
import tempfile
import unittest
from pathlib import Path

from odessus.agent_containers import sbx_option
from odessus.docker_sandbox_executor import (
    DockerSandboxExecutor,
    DockerSandboxMode,
    evaluate_sbx_policy,
    remove_session_sandboxes,
    sbx_doctor,
)
from odessus.egress_policy import EgressAllowlist
from odessus.evidence import EvidenceWriter
from odessus.models import (
    ExecutionRequest,
    NetworkAccess,
    OperationKind,
    TaskRequirements,
)

ALLOW = EgressAllowlist.from_values(["api.example.com:443", "registry.npmjs.org:443"])
GOOD_POLICY = (
    "TYPE     RULE\n"
    "network  allow api.example.com:443\n"
    "network  allow registry.npmjs.org\n"
)


class FakeSbx:
    """Canned `sbx` CLI keyed on the verb."""

    def __init__(self, *, policy=GOOD_POLICY, ls_ok=True, create_rc=0,
                 exec_rc=0, exec_stdout="", exec_stderr="", rm_rc=0,
                 raise_on_exec=None, raise_on_ls=None, ls_stderr=""):
        self.ls_stderr = ls_stderr
        self.policy = policy
        self.ls_ok = ls_ok
        self.create_rc = create_rc
        self.exec_rc = exec_rc
        self.exec_stdout = exec_stdout
        self.exec_stderr = exec_stderr
        self.rm_rc = rm_rc
        self.raise_on_exec = raise_on_exec
        self.raise_on_ls = raise_on_ls
        self.calls: list[list[str]] = []
        self.raw_calls: list[list[str]] = []

    def __call__(self, args, timeout):
        assert args[1] == "--no-input", "every sbx call must disable prompts"
        self.raw_calls.append(list(args))
        args = [args[0], *args[2:]]
        self.calls.append(list(args))
        verb = args[1]
        if verb == "ls":
            if self.raise_on_ls:
                raise self.raise_on_ls
            return subprocess.CompletedProcess(
                args, 0 if self.ls_ok else 1, "SANDBOX\n", self.ls_stderr
            )
        if verb == "policy":
            return subprocess.CompletedProcess(args, 0, self.policy, "")
        if verb == "create":
            return subprocess.CompletedProcess(args, self.create_rc, "", "create failed" if self.create_rc else "")
        if verb == "exec":
            if self.raise_on_exec:
                raise self.raise_on_exec
            return subprocess.CompletedProcess(args, self.exec_rc, self.exec_stdout, self.exec_stderr)
        if verb == "rm":
            return subprocess.CompletedProcess(args, self.rm_rc, "", "rm failed" if self.rm_rc else "")
        raise AssertionError(f"unexpected sbx verb {verb}")

    def verbs(self):
        return [call[1] for call in self.calls]


def requirements(**overrides):
    values = dict(network=NetworkAccess.ALLOWLISTED, shell=True)
    values.update(overrides)
    return TaskRequirements(**values)


def make(directory, runner=None, **kwargs):
    workspace = Path(directory) / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "data.txt").write_text("odessus", encoding="utf-8")
    kwargs.setdefault("allowlist", ALLOW)
    return DockerSandboxExecutor(
        workspace,
        kwargs.pop("requirements", requirements()),
        runner=runner or FakeSbx(),
        **kwargs,
    )


COMMAND = ExecutionRequest(OperationKind.RUN_COMMAND, "", argv=("echo", "hi"))
INSPECT = ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt")


class PolicyEvaluationTests(unittest.TestCase):
    def test_exact_subset_of_allowlist_is_accepted(self):
        self.assertEqual(evaluate_sbx_policy(GOOD_POLICY, ALLOW).issues, ())

    def test_wildcards_are_rejected(self):
        listing = GOOD_POLICY + "network  allow *.googleapis.com\n"
        issues = evaluate_sbx_policy(listing, ALLOW).issues
        self.assertTrue(any("wildcard" in issue for issue in issues))

    def test_host_outside_allowlist_is_rejected(self):
        listing = GOOD_POLICY + "network  allow github.com:443\n"
        issues = evaluate_sbx_policy(listing, ALLOW).issues
        self.assertTrue(any("github.com" in issue for issue in issues))

    def test_port_must_match_when_rule_names_one(self):
        issues = evaluate_sbx_policy("network allow api.example.com:22\n", ALLOW).issues
        self.assertTrue(issues)

    def test_unparseable_listing_fails_closed(self):
        issues = evaluate_sbx_policy("no rules configured\n", ALLOW).issues
        self.assertTrue(any("no recognizable" in issue for issue in issues))

    def test_words_like_block_cannot_hide_an_offending_host(self):
        listing = "network allow evil.example.org:443 (not blocked)\n" + GOOD_POLICY
        self.assertTrue(evaluate_sbx_policy(listing, ALLOW).issues)


class CapabilityTests(unittest.TestCase):
    def test_ready_when_cli_present_and_policy_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(make(tmp).can_run(COMMAND).supported)

    def test_blocks_when_cli_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = make(tmp, FakeSbx(raise_on_ls=FileNotFoundError())).can_run(COMMAND)
            self.assertFalse(report.supported)
            self.assertIn("not installed", "; ".join(report.reasons))

    def test_blocks_offline_requests_because_sbx_cannot_guarantee_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            executor = make(tmp, requirements=requirements(network=NetworkAccess.NONE))
            report = executor.can_run(COMMAND)
            self.assertFalse(report.supported)
            self.assertIn("network none", "; ".join(report.reasons))

    def test_blocks_empty_allowlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(make(tmp, allowlist=EgressAllowlist()).can_run(COMMAND).supported)

    def test_blocks_wildcard_default_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx(policy="network allow *.googleapis.com\n")
            self.assertFalse(make(tmp, runner).can_run(COMMAND).supported)

    def test_never_places_secrets_in_the_sandbox_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = make(tmp, env={"TOKEN": "s3cret"}).can_run(COMMAND)
            self.assertFalse(report.supported)
            self.assertIn("sbx secret set", "; ".join(report.reasons))

    def test_command_requires_declared_capability(self):
        with tempfile.TemporaryDirectory() as tmp:
            executor = make(tmp, requirements=requirements(shell=False))
            self.assertFalse(executor.can_run(COMMAND).supported)

    def test_blocks_workspace_escape(self):
        with tempfile.TemporaryDirectory() as tmp:
            request = ExecutionRequest(OperationKind.INSPECT_FILE, "../etc/passwd")
            self.assertFalse(make(tmp).can_run(request).supported)

    def test_blocked_execution_never_touches_sbx_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx(policy="network allow *.googleapis.com\n")
            result = make(tmp, runner).execute(COMMAND)
            self.assertEqual(result.status, "blocked")
            self.assertNotIn("create", runner.verbs())
            self.assertNotIn("exec", runner.verbs())


class ExecutionTests(unittest.TestCase):
    def test_command_creates_execs_in_workspace_without_a_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx(exec_stdout="hi\n")
            executor = make(tmp, runner)
            with tempfile.TemporaryDirectory() as evidence_dir:
                evidence = EvidenceWriter(Path(evidence_dir))
                result = executor.execute(COMMAND, evidence)
                events = (Path(evidence_dir) / "events.jsonl").read_text()
                stdout = (Path(evidence_dir) / "stdout.txt").read_text()

            self.assertEqual(result.status, "succeeded")
            create = next(c for c in runner.calls if c[1] == "create")
            name = create[3]
            self.assertEqual(create[:3], ["sbx", "create", "--name"])
            self.assertEqual(create[4:], ["shell", str(executor.workspace_root)])
            self.assertTrue(name.startswith("odessus-"))
            run = next(c for c in runner.calls if c[1] == "exec")
            self.assertEqual(
                run,
                ["sbx", "exec", "--workdir", str(executor.workspace_root), name, "--", "echo", "hi"],
            )
            self.assertEqual(stdout, "hi\n")
            self.assertIn("docker_sandbox_started", events)
            self.assertIn("sbx_global_policy_verified", events)

    def test_nonzero_exit_fails_with_stderr_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx(exec_rc=3, exec_stderr="boom\n")
            result = make(tmp, runner).execute(COMMAND)
            self.assertEqual(result.status, "failed")
            self.assertIn("boom", result.error)

    def test_timeout_fails_without_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx(raise_on_exec=subprocess.TimeoutExpired("sbx", 1))
            result = make(tmp, runner).execute(COMMAND)
            self.assertEqual(result.status, "failed")
            self.assertIn("timed out", result.error)

    def test_create_failure_fails_and_attempts_best_effort_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx(create_rc=1)
            result = make(tmp, runner).execute(COMMAND)
            self.assertEqual(result.status, "failed")
            self.assertIn("rm", runner.verbs())
            self.assertNotIn("exec", runner.verbs())

    def test_inspect_file_verifies_checksum_inside_the_sandbox(self):
        sha = hashlib.sha256(b"odessus").hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx(exec_stdout=f"{sha}  data.txt\n")
            result = make(tmp, runner).execute(INSPECT)
            self.assertEqual(result.status, "succeeded")
            self.assertEqual(result.value, f"sha256:{sha}")

    def test_inspect_file_detects_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx(exec_stdout=f"{'0' * 64}  data.txt\n")
            result = make(tmp, runner).execute(INSPECT)
            self.assertEqual(result.status, "failed")
            self.assertIn("mismatch", result.error)

    def test_every_sbx_call_disables_interactive_prompts(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx()
            executor = make(tmp, runner)
            executor.execute(COMMAND)
            executor.close()
            self.assertTrue(runner.raw_calls)
            self.assertTrue(all(call[1] == "--no-input" for call in runner.raw_calls))

    def test_removal_is_forced_so_the_confirmation_prompt_cannot_block_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx()
            executor = make(tmp, runner)
            executor.execute(COMMAND)
            executor.close()
            rm = next(c for c in runner.calls if c[1] == "rm")
            self.assertEqual(rm[:3], ["sbx", "rm", "--force"])

    def test_exit_125_is_reported_as_sbx_failure_not_command_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx(exec_rc=125, exec_stderr="sandbox does not exist")
            result = make(tmp, runner).execute(COMMAND)
            self.assertEqual(result.status, "failed")
            self.assertIn("sbx could not run the command", result.error)

    def test_exit_127_means_command_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = make(tmp, FakeSbx(exec_rc=127)).execute(COMMAND)
            self.assertIn("command not found", result.error)


class CleanupTests(unittest.TestCase):
    def test_close_removes_the_sandbox_exactly_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx()
            executor = make(tmp, runner)
            executor.execute(COMMAND)
            executor.close()
            executor.close()
            self.assertEqual(runner.verbs().count("rm"), 1)
            self.assertEqual(executor.cleanup_status, "clean")

    def test_failed_removal_is_reported_incomplete(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx(rm_rc=1)
            executor = make(tmp, runner)
            executor.execute(COMMAND)
            executor.close()
            self.assertEqual(executor.cleanup_status, "incomplete")

    def test_close_without_execution_does_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx()
            make(tmp, runner).close()
            self.assertEqual(runner.calls, [])


class DoctorTests(unittest.TestCase):
    def test_reachable_cli_is_available(self):
        self.assertTrue(sbx_doctor(runner=FakeSbx()).available)

    def test_missing_cli_reports_install_hint(self):
        report = sbx_doctor(runner=FakeSbx(raise_on_ls=FileNotFoundError()))
        self.assertFalse(report.available)
        self.assertIn("not installed", report.issues[0])

    def test_not_signed_in_reports_the_login_command(self):
        report = sbx_doctor(
            runner=FakeSbx(ls_ok=False, ls_stderr="error: not signed in to Docker")
        )
        self.assertFalse(report.available)
        self.assertIn("sbx login", " ".join(report.issues))

    def test_failing_cli_is_unavailable(self):
        self.assertFalse(sbx_doctor(runner=FakeSbx(ls_ok=False)).available)

    def test_unauthenticated_report_exposes_auth_fix_and_fallback(self):
        report = sbx_doctor(
            runner=FakeSbx(ls_ok=False, ls_stderr="error: not signed in to Docker")
        )
        self.assertTrue(report.installed)
        self.assertFalse(report.authenticated)
        self.assertIn("sbx login", report.fix or "")
        self.assertEqual(report.fallback_mode, "docker")

    def test_clone_mode_and_session_harness_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = FakeSbx()
            executor = make(
                tmp,
                runner,
                mode=DockerSandboxMode.CLONE,
                session_id="9b1deb4d3b7d4bad9bdd2b0d7b3dcb6d",
                harness_name="claude",
            )
            with tempfile.TemporaryDirectory() as evidence_dir:
                evidence = EvidenceWriter(Path(evidence_dir))
                result = executor.execute(COMMAND, evidence)
                events = (Path(evidence_dir) / "events.jsonl").read_text()

            self.assertEqual(result.status, "succeeded")
            create = next(c for c in runner.calls if c[1] == "create")
            self.assertIn("--clone", create)
            self.assertTrue(create[3].startswith("odessus-9b1deb4d3b7d-"))
            self.assertIn('"sandbox_mode": "clone"', events)
            self.assertIn('"odessus.session": "9b1deb4d3b7d4bad9bdd2b0d7b3dcb6d"', events)
            self.assertIn('"odessus.harness": "claude"', events)

    def test_remove_session_sandboxes_removes_matching_only(self):
        removed_calls: list[list[str]] = []

        def runner(args, timeout):
            verb = args[2]
            if verb == "ls":
                return subprocess.CompletedProcess(
                    args,
                    0,
                    "SANDBOX\nodessus-abc123def456-111111  running\nodessus-other000000-222222  running\n",
                    "",
                )
            if verb == "rm":
                removed_calls.append(list(args))
                return subprocess.CompletedProcess(args, 0, "", "")
            raise AssertionError(f"unexpected verb {verb}")

        removed = remove_session_sandboxes("abc123def4567890", runner=runner)
        self.assertEqual(removed, ("odessus-abc123def456-111111",))
        self.assertEqual(len(removed_calls), 1)

    def test_sbx_option_reports_availability_and_modes(self):
        ready = sbx_option("claude", runner=FakeSbx())
        self.assertTrue(ready.available)
        self.assertEqual(ready.mode, "docker_sandbox")
        self.assertEqual(ready.modes, ("direct_mount", "clone"))

        unauth = sbx_option(
            "claude",
            runner=FakeSbx(ls_ok=False, ls_stderr="not signed in"),
        )
        self.assertFalse(unauth.available)
        self.assertIn("sbx login", unauth.fix or "")
        self.assertEqual(unauth.modes, ("direct_mount", "clone"))


if __name__ == "__main__":
    unittest.main()
