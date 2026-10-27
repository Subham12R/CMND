import json
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from odessus.daemon.auth import load_or_create_operator_key
from odessus.daemon.client import DaemonClient, RpcCallError
from odessus.daemon.domain import DomainError
from odessus.daemon.effects import EffectWorker, RunnerUnavailable
from odessus.daemon.environment import agent_environment
from odessus.daemon.rpc import OPERATOR_PROOF_REQUIRED, DaemonServer
from odessus.daemon.secret_store import FileSecretStore
from odessus.daemon.trusted_host import TrustedHostRunner, build_launch
from odessus.host_process import HostProcessSupervisor

from test_daemon_bus import Harness, cid


# A stand-in agent CLI: reports what it was given, then edits its workspace.
FAKE_AGENT = """#!{python}
import json, os, sys, time
prompt = sys.stdin.read()
seen_before = os.path.exists("agent-wrote.txt")
if "SLEEP" in prompt:
    time.sleep(30)
if "STREAM" in prompt:
    print("first", flush=True)
    time.sleep(1.5)
    print("second", flush=True)
with open("agent-wrote.txt", "w") as handle:
    handle.write("ok")
print(json.dumps({{
    "argv": sys.argv,
    "stdin": prompt,
    "cwd": os.getcwd(),
    "env": sorted(os.environ),
    "seen_before": seen_before,
    "has_odessus_dir": os.path.exists(".odessus"),
}}))
"""


def write_fake_agent(directory: Path, name: str = "claude") -> Path:
    path = directory / name
    path.write_text(FAKE_AGENT.format(python=sys.executable), encoding="utf-8")
    path.chmod(0o755)
    return path


class TrustedHostHarness(Harness):
    def connect(self, executable, driver="claude", **extra):
        params = {"executable": str(executable), "driver": driver, **extra}
        return self.bus.dispatch("profile.connect", params, cid()).receipt.result["profile"]

    def send_trusted(self, step, profile, text="go", **extra):
        params = {
            "step_id": step["id"],
            "agent_profile_id": profile["id"],
            "execution_target": "trusted_host",
            "text": text,
            **extra,
        }
        return self.bus.dispatch("thread.send", params, cid()).receipt.result

    def decide(self, approval, decision="grant"):
        params = {"approval_id": approval["id"], "decision": decision}
        return self.bus.dispatch("approval.decide", params, cid()).receipt.result


class TrustedHostDomainTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.h = TrustedHostHarness(self.root)
        self.addCleanup(self.h.store.close)
        self.agent = write_fake_agent(self.root)
        self.profile = self.h.connect(self.agent)

    def assertDomainError(self, code, call):
        with self.assertRaises(DomainError) as caught:
            call()
        self.assertEqual(caught.exception.code, code, caught.exception.message)

    def test_profile_connect_validates_the_executable_and_template(self):
        plain = self.root / "plain.txt"
        plain.write_text("not runnable")
        cases = {
            "relative path": {"executable": "bin/claude", "driver": "claude"},
            "missing file": {"executable": str(self.root / "nope"), "driver": "claude"},
            "not executable": {"executable": str(plain), "driver": "claude"},
            "unknown driver": {"executable": str(self.agent), "driver": "copilot"},
            "args on a known driver": {"executable": str(self.agent), "driver": "claude", "launch_args": ["{prompt}"]},
            "custom without prompt": {"executable": str(self.agent), "driver": "custom", "launch_args": ["run"]},
            "unknown placeholder": {"executable": str(self.agent), "driver": "custom", "launch_args": ["{prompt}", "{home}"]},
        }
        for name, params in cases.items():
            with self.subTest(name):
                self.assertDomainError("invalid_params", lambda: self.h.bus.dispatch("profile.connect", params, cid()))

    def test_profile_connect_is_idempotent_and_credential_free(self):
        events = len(self.h.store.events_after(0))
        again = self.h.connect(self.agent)
        self.assertEqual(again, self.profile)
        self.assertEqual(len(self.h.store.events_after(0)), events)
        self.assertEqual(
            set(self.profile),
            {"id", "display_name", "driver", "executable", "launch_args", "readiness", "connected_at"},
        )
        self.assertEqual(self.profile["executable"], str(self.agent))

    def test_profile_keeps_the_stable_path_not_the_versioned_target(self):
        versioned = self.root / "Caskroom" / "1.0"
        versioned.mkdir(parents=True)
        target = write_fake_agent(versioned)
        link = self.root / "bin" / "claude"
        link.parent.mkdir()
        link.symlink_to(target)

        profile = self.h.connect(self.root / "bin" / ".." / "bin" / "claude")
        self.assertEqual(profile["executable"], str(link))
        self.assertEqual(profile["display_name"], "claude")
        self.assertEqual(self.h.connect(link)["id"], profile["id"])

    def test_trusted_host_send_waits_for_approval_and_queues_nothing(self):
        _, step = self.h.approved_step()
        sent = self.h.send_trusted(step, self.profile, driver="agy")

        self.assertEqual(sent["run"]["status"], "waiting")
        self.assertEqual(sent["thread"]["status"], "waiting")
        self.assertEqual(sent["thread"]["provider_ref"]["driver"], "claude")  # from the profile
        self.assertEqual(sent["approval"]["status"], "pending")
        self.assertIn("unsandboxed", sent["approval"]["warning"])
        self.assertEqual(self.h.store.effects(), [])

    def test_trusted_host_needs_a_connected_profile(self):
        _, step = self.h.approved_step()
        ghost = {"id": "00000000-0000-4000-8000-000000000009"}
        self.assertDomainError("not_found", lambda: self.h.send_trusted(step, ghost))

    def test_high_sensitivity_steps_never_run_on_trusted_host(self):
        project = self.h.bus.dispatch("project.register", {"path": str(self.h.repo)}, cid()).receipt.result["project"]
        created = self.h.bus.dispatch(
            "plan.create", {"project_id": project["id"], "goal": "rotate keys", "sensitivity": "high"}, cid()
        ).receipt.result
        self.h.bus.dispatch("plan.approve", {"plan_id": created["plan"]["id"]}, cid())
        self.assertDomainError("blocked", lambda: self.h.send_trusted(created["steps"][0], self.profile))

    def test_grant_releases_exactly_one_start_effect(self):
        _, step = self.h.approved_step()
        sent = self.h.send_trusted(step, self.profile, text="add a flag")
        decided = self.h.decide(sent["approval"])

        self.assertEqual(decided["approval"]["status"], "granted")
        self.assertEqual(decided["run"]["status"], "queued")
        [effect] = self.h.store.effects("pending")
        self.assertEqual(effect.kind, "provider.turn.start")
        self.assertEqual(effect.payload["approval_id"], sent["approval"]["id"])
        self.assertEqual(effect.payload["text"], "add a flag")
        self.assertDomainError("invalid_state", lambda: self.h.decide(sent["approval"]))

    def test_deny_cancels_the_run(self):
        _, step = self.h.approved_step()
        sent = self.h.send_trusted(step, self.profile)
        decided = self.h.decide(sent["approval"], "deny")

        self.assertEqual(decided["run"]["status"], "cancelled")
        self.assertEqual(self.h.store.projection("thread", sent["thread"]["id"])["status"], "idle")
        self.assertEqual(self.h.store.effects(), [])

    def test_interrupt_while_waiting_withdraws_the_approval(self):
        _, step = self.h.approved_step()
        sent = self.h.send_trusted(step, self.profile)
        self.h.bus.dispatch("run.interrupt", {"run_id": sent["run"]["id"]}, cid())

        self.assertEqual(self.h.store.projection("run", sent["run"]["id"])["status"], "interrupted")
        self.assertEqual(self.h.store.projection("approval", sent["approval"]["id"])["status"], "withdrawn")
        self.assertEqual(self.h.store.effects(), [])
        self.assertDomainError("invalid_state", lambda: self.h.decide(sent["approval"]))

    def test_each_run_on_a_trusted_host_thread_needs_its_own_approval(self):
        _, step = self.h.approved_step()
        first = self.h.send_trusted(step, self.profile)
        self.h.decide(first["approval"])
        self.h.bus.dispatch_internal("run.finished", {"run_id": first["run"]["id"], "status": "completed"}, cid())

        second = self.h.bus.dispatch(
            "thread.send", {"thread_id": first["thread"]["id"], "text": "next"}, cid()
        ).receipt.result
        self.assertEqual(second["run"]["status"], "waiting")
        self.assertNotEqual(second["approval"]["id"], first["approval"]["id"])


class LaunchRecipeTests(unittest.TestCase):
    workspace = Path("/tmp/ws")

    def profile(self, driver, **extra):
        return {"driver": driver, "executable": f"/usr/local/bin/{driver}", **extra}

    def test_stdin_drivers_keep_the_prompt_out_of_argv(self):
        prompt = "fix the secret-handling bug"
        for driver in ("claude", "codex", "agy"):
            with self.subTest(driver=driver):
                launch = build_launch(self.profile(driver), prompt, self.workspace)
                self.assertEqual(launch.prompt_transport, "stdin")
                self.assertFalse(any(prompt in argument for argument in launch.argv))
                self.assertIn(prompt, launch.stdin.decode())

    def test_agy_gets_its_verified_stream_json_turn(self):
        launch = build_launch(self.profile("agy"), "hi", self.workspace)
        self.assertEqual(launch.argv[1:], ("--input-format", "stream-json", "--output-format", "stream-json", "--print="))
        line = json.loads(launch.stdin.decode())
        self.assertEqual(line, {"event": "user", "message": {"role": "user", "content": "hi"}})

    def test_argv_drivers_say_so(self):
        launch = build_launch(self.profile("gemini"), "hi", self.workspace)
        self.assertEqual(launch.prompt_transport, "argv")
        self.assertEqual(launch.argv, ("/usr/local/bin/gemini", "--prompt", "hi"))
        self.assertIsNone(launch.stdin)

    def test_custom_template_substitutes_in_one_pass(self):
        profile = self.profile("custom", launch_args=["--cwd={workspace}", "{prompt}"])
        launch = build_launch(profile, "literal {workspace} text", self.workspace)
        self.assertEqual(launch.argv[1:], ("--cwd=/tmp/ws", "literal {workspace} text"))

    def test_driver_without_a_recipe_is_unavailable(self):
        with self.assertRaises(RunnerUnavailable):
            build_launch(self.profile("cursor_agent"), "hi", self.workspace)


class AgentEnvironmentTests(unittest.TestCase):
    source = {
        "PATH": "/usr/bin",
        "HOME": "/Users/me",
        "LC_ALL": "en_US.UTF-8",
        "HTTPS_PROXY": "http://proxy:3128",
        "CLAUDE_CONFIG_DIR": "/Users/me/.claude",
        "ANTHROPIC_API_KEY": "sk-ant-x",
        "OPENAI_API_KEY": "sk-x",
        "GITHUB_TOKEN": "ghp_x",
        "AWS_SECRET_ACCESS_KEY": "x",
        "ODESSUS_ROUTER_MODEL": "m",
        "DYLD_INSERT_LIBRARIES": "/tmp/x.dylib",
    }

    def test_only_allowlisted_keys_pass(self):
        env = agent_environment("claude", source=self.source)
        self.assertEqual(set(env), {"PATH", "HOME", "LC_ALL", "HTTPS_PROXY", "CLAUDE_CONFIG_DIR"})

    def test_driver_keys_stay_with_their_driver(self):
        self.assertNotIn("CLAUDE_CONFIG_DIR", agent_environment("codex", source=self.source))

    def test_credential_names_never_pass_even_when_listed(self):
        env = agent_environment("claude", source=self.source, extra_keys={"GITHUB_TOKEN"})
        self.assertNotIn("GITHUB_TOKEN", env)


class SupervisorStdinTests(unittest.TestCase):
    def test_large_stdin_is_delivered_without_blocking(self):
        payload = b"x" * 300_000  # well past the pipe buffer
        script = "import sys; print(len(sys.stdin.buffer.read()))"
        result = HostProcessSupervisor().start(
            [sys.executable, "-c", script], cwd=Path(tempfile.gettempdir()).resolve(), stdin=payload
        ).wait(timeout_seconds=20)
        self.assertEqual(result.status, "completed", result.stderr)
        self.assertEqual(result.stdout.strip(), str(len(payload)))

    def test_environment_can_be_exactly_what_is_given(self):
        script = "import json, os; print(json.dumps(sorted(os.environ)))"
        with mock.patch.dict(os.environ, {"ODESSUS_TEST_LEAK": "1"}):
            result = HostProcessSupervisor().start(
                [sys.executable, "-c", script],
                cwd=Path(tempfile.gettempdir()).resolve(),
                env={"ONLY_THIS": "1"},
                inherit_environment=False,
            ).wait(timeout_seconds=20)
        keys = set(json.loads(result.stdout))
        self.assertIn("ONLY_THIS", keys)
        self.assertNotIn("ODESSUS_TEST_LEAK", keys)


class TrustedHostRunnerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.h = TrustedHostHarness(self.root)
        self.addCleanup(self.h.store.close)
        (self.h.repo / "README.md").write_text("hello\n")
        (self.h.repo / ".odessus").mkdir()
        (self.h.repo / ".odessus" / "local.json").write_text("{}")
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.agent = write_fake_agent(self.bin)
        self.profile = self.h.connect(self.agent)
        self.state = self.root / "state"
        self.runner = TrustedHostRunner(
            self.h.store,
            workspaces_root=self.state / "workspaces",
            runs_root=self.state / "runs",
            environ={
                "PATH": "/usr/bin:/bin",
                "HOME": str(self.root),
                "ANTHROPIC_API_KEY": "sk-ant-should-not-leak",
                "GITHUB_TOKEN": "ghp-should-not-leak",
            },
            timeout_seconds=20,
        )
        self.worker = EffectWorker(self.h.store, self.h.bus, {"trusted_host": self.runner})
        self.addCleanup(self.worker.stop)

    def granted_run(self, text="add a --version flag", step=None, thread_id=None):
        if thread_id is None:
            step = step or self.h.approved_step()[1]
            sent = self.h.send_trusted(step, self.profile, text=text)
        else:
            sent = self.h.bus.dispatch("thread.send", {"thread_id": thread_id, "text": text}, cid()).receipt.result
        self.h.decide(sent["approval"])
        return sent

    def report(self, run_id):
        return json.loads((self.state / "runs" / run_id / "stdout.log").read_text())

    def test_headless_turn_runs_as_a_run_with_the_prompt_on_stdin(self):
        sent = self.granted_run()
        self.worker.drain()

        run = self.h.store.projection("run", sent["run"]["id"])
        self.assertEqual(run["status"], "completed")
        self.assertEqual(run["isolation_mode"], "trusted_host")
        report = self.report(run["id"])
        self.assertEqual(report["argv"], [str(self.agent.resolve()), "--print"])
        self.assertEqual(report["stdin"], "add a --version flag")
        started = [e for e in self.h.store.events_after(0) if e.type == "run.started"][0].payload["process"]
        self.assertEqual(started["prompt_transport"], "stdin")
        self.assertIsInstance(started["started_at"], str)
        self.assertNotIn("add a --version flag", json.dumps(started))

    def test_agent_works_in_a_copy_never_the_checkout(self):
        sent = self.granted_run()
        self.worker.drain()

        report = self.report(sent["run"]["id"])
        workspace = self.state / "workspaces" / sent["thread"]["plan_id"] / "workspace"
        self.assertEqual(Path(report["cwd"]).resolve(), workspace.resolve())
        self.assertTrue((workspace / "agent-wrote.txt").exists())
        self.assertTrue((workspace / "README.md").exists())
        self.assertFalse(report["has_odessus_dir"])
        self.assertFalse((self.h.repo / "agent-wrote.txt").exists())

    def test_later_runs_on_the_plan_see_earlier_edits(self):
        first = self.granted_run()
        self.worker.drain()
        self.assertFalse(self.report(first["run"]["id"])["seen_before"])
        second = self.granted_run("again", thread_id=first["thread"]["id"])
        self.worker.drain()
        self.assertTrue(self.report(second["run"]["id"])["seen_before"])

    def test_environment_is_allowlisted(self):
        sent = self.granted_run()
        self.worker.drain()
        env = set(self.report(sent["run"]["id"])["env"])
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertIn("PATH", env)

    def test_output_files_are_owner_only(self):
        sent = self.granted_run()
        self.worker.drain()
        run_dir = self.state / "runs" / sent["run"]["id"]
        self.assertEqual(stat.S_IMODE(run_dir.stat().st_mode), 0o700)
        for name in ("stdout.log", "stderr.log"):
            with self.subTest(name=name):
                self.assertEqual(stat.S_IMODE((run_dir / name).stat().st_mode), 0o600)

    def test_interrupt_stops_the_agent_process_group(self):
        sent = self.granted_run("SLEEP please")
        self.assertTrue(self.worker.run_once())
        deadline = time.monotonic() + 5
        while self.h.store.projection("run", sent["run"]["id"])["status"] != "running":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)

        self.h.bus.dispatch("run.interrupt", {"run_id": sent["run"]["id"]}, cid())
        self.worker.drain()
        run = self.h.store.projection("run", sent["run"]["id"])
        self.assertEqual(run["status"], "interrupted")

    def test_output_streams_as_events_while_the_turn_runs(self):
        sent = self.granted_run("STREAM please")
        run_id = sent["run"]["id"]
        self.assertTrue(self.worker.run_once())

        deadline = time.monotonic() + 5
        while True:
            outputs = [e for e in self.h.store.events_after(0) if e.type == "run.output"]
            if any("first" in e.payload["text"] for e in outputs):
                break
            self.assertLess(time.monotonic(), deadline, "no live output event")
            time.sleep(0.02)
        self.assertEqual(self.h.store.projection("run", run_id)["status"], "running")
        self.assertIn(b"first", (self.state / "runs" / run_id / "stdout.log").read_bytes())

        self.worker.drain()
        events = [e for e in self.h.store.events_after(0) if e.aggregate_id == run_id]
        types = [e.type for e in events]
        self.assertLess(types.index("run.started"), types.index("run.output"))
        self.assertEqual(types[-1], "run.completed")
        stdout = "".join(e.payload["text"] for e in events if e.type == "run.output" and e.payload["stream"] == "stdout")
        self.assertEqual(stdout, (self.state / "runs" / run_id / "stdout.log").read_text())

    def test_no_launch_without_a_granted_approval(self):
        _, step = self.h.approved_step()
        sent = self.h.send_trusted(step, self.profile)
        payload = {**sent["approval"]["launch"], "approval_id": sent["approval"]["id"]}
        with self.assertRaises(RunnerUnavailable):
            self.runner.start(payload)  # still pending
        with self.assertRaises(RunnerUnavailable):
            self.runner.start({**payload, "approval_id": None})

    def test_profile_survives_a_package_upgrade(self):
        # Homebrew-style layout: a stable link into a versioned directory.
        (self.root / "Caskroom" / "1.0").mkdir(parents=True)
        old = write_fake_agent(self.root / "Caskroom" / "1.0")
        link = self.bin / "claude-link"
        link.symlink_to(old)
        self.profile = self.h.connect(link, display_name="claude")

        (self.root / "Caskroom" / "2.0").mkdir()
        new = write_fake_agent(self.root / "Caskroom" / "2.0")
        shutil.rmtree(old.parent)  # the upgrade removes the old version
        link.unlink()
        link.symlink_to(new)

        sent = self.granted_run()
        self.worker.drain()
        self.assertEqual(self.h.store.projection("run", sent["run"]["id"])["status"], "completed")
        self.assertEqual(self.report(sent["run"]["id"])["argv"][0], str(link))
        started = [e for e in self.h.store.events_after(0) if e.type == "run.started"][0].payload["process"]
        self.assertEqual(started["executable"], str(new.resolve()))

    def test_a_dangling_link_fails_the_run_honestly(self):
        target = write_fake_agent(self.root, "agent-target")
        link = self.bin / "claude-link"
        link.symlink_to(target)
        self.profile = self.h.connect(link)
        target.unlink()

        sent = self.granted_run()
        self.worker.drain()
        self.assertEqual(self.h.store.projection("run", sent["run"]["id"])["status"], "failed")

    def test_a_removed_executable_fails_the_run_honestly(self):
        sent = self.granted_run()
        self.agent.unlink()
        self.worker.drain()
        run = self.h.store.projection("run", sent["run"]["id"])
        self.assertEqual(run["status"], "failed")
        reason = [e for e in self.h.store.events_after(0) if e.type == "run.failed"][0].payload["reason"]
        self.assertIn("no longer runnable", reason)


class FakeReader:
    def __init__(self, **documents):
        self.documents = documents

    def projection(self, kind, identifier):
        return self.documents.get(kind)

    def projections(self, kind):
        return [self.documents[kind]] if kind in self.documents else []


class CheckoutGuardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()

    def runner(self, plan, workspaces_root):
        reader = FakeReader(
            thread={"plan_id": "p"},
            plan={"id": "p", "project_id": "j", **plan},
            project={"path": str(self.repo)},
        )
        return TrustedHostRunner(reader, workspaces_root=workspaces_root, runs_root=self.root / "runs")

    def test_a_worktree_inside_the_checkout_is_refused(self):
        for worktree in (self.repo, self.repo / "sub"):
            with self.subTest(worktree=worktree):
                runner = self.runner({"worktree_path": str(worktree)}, self.root / "ws")
                with self.assertRaises(RunnerUnavailable):
                    runner._workspace("t")

    def test_state_inside_the_checkout_is_refused(self):
        runner = self.runner({}, self.repo / ".state" / "workspaces")
        with self.assertRaises(RunnerUnavailable):
            runner._workspace("t")


class TrustedHostRpcTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ods-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.h = TrustedHostHarness(self.root)
        self.addCleanup(self.h.store.close)
        self.key = load_or_create_operator_key(FileSecretStore(self.root / "secrets"))
        self.socket_path = self.root / "run" / "d.sock"
        server = DaemonServer(self.socket_path, store=self.h.store, bus=self.h.bus, operator_key=self.key)
        server.start()
        self.addCleanup(server.stop)
        self.agent = write_fake_agent(self.root)

    def client(self, operator):
        client = DaemonClient(self.socket_path, operator_key=self.key if operator else None)
        self.addCleanup(client.close)
        return client

    def test_only_the_operator_connects_profiles_and_grants_launches(self):
        agent_client, operator = self.client(False), self.client(True)
        params = {"executable": str(self.agent), "driver": "claude"}
        with self.assertRaises(RpcCallError) as caught:
            agent_client.command("profile.connect", params)
        self.assertEqual(caught.exception.code, OPERATOR_PROOF_REQUIRED)
        profile = operator.command("profile.connect", params)["result"]["profile"]

        _, step = self.h.approved_step()
        sent = agent_client.command(
            "thread.send",
            {"step_id": step["id"], "agent_profile_id": profile["id"], "execution_target": "trusted_host", "text": "go"},
        )["result"]
        decide = {"approval_id": sent["approval"]["id"], "decision": "grant"}
        with self.assertRaises(RpcCallError) as caught:
            agent_client.command("approval.decide", decide)
        self.assertEqual(caught.exception.code, OPERATOR_PROOF_REQUIRED)
        self.assertEqual(self.h.store.projection("run", sent["run"]["id"])["status"], "waiting")

        operator.command("approval.decide", decide)
        self.assertEqual(self.h.store.projection("run", sent["run"]["id"])["status"], "queued")


if __name__ == "__main__":
    unittest.main()
