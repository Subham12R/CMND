import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from odessus.daemon.launchd import (
    AGENTS_DIR_ENV,
    LABEL,
    LAUNCHCTL_ENV,
    LaunchAgentManager,
    LaunchdError,
    launch_agent_plist,
)


# A stand-in for /bin/launchctl that behaves like launchd for one GUI domain:
# bootstrap really starts ProgramArguments the way launchd would (plist
# environment plus HOME/USER, cwd, log redirection), bootout stops it.
FAKE_LAUNCHCTL = r'''#!{python}
import json, os, plistlib, signal, subprocess, sys, time
from pathlib import Path

state_file = Path(__file__).with_suffix(".json")
state = json.loads(state_file.read_text()) if state_file.exists() else {{"loaded": {{}}, "calls": []}}
args = sys.argv[1:]
state["calls"].append(args)

def finish(code, out="", err=""):
    state_file.write_text(json.dumps(state))
    if out: print(out)
    if err: print(err, file=sys.stderr)
    sys.exit(code)

def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True

command = args[0]
if command == "print":
    label = args[1].rsplit("/", 1)[-1]
    job = state["loaded"].get(label)
    if job is None:
        finish(113, err=f'Could not find service "{{label}}" in domain for user gui: 501')
    running = job["pid"] is not None and alive(job["pid"])
    finish(0, out=f"{{args[1]}} = {{{{\n\tstate = {{'running' if running else 'not running'}}\n"
                  f"\tpid = {{job['pid'] if running else ''}}\n\tlast exit code = (never exited)\n}}}}")
if command == "bootstrap":
    plist = plistlib.loads(Path(args[2]).read_bytes())
    if plist["Label"] in state["loaded"]:
        finish(5, err="Bootstrap failed: 5: Input/output error")
    pid = None
    if os.environ.get("FAKE_LAUNCHD_SPAWN") == "1":
        env = {{**plist.get("EnvironmentVariables", {{}}), "HOME": os.environ["HOME"], "USER": os.environ.get("USER", "")}}
        log = open(plist["StandardErrorPath"], "ab")
        pid = subprocess.Popen(plist["ProgramArguments"], cwd=plist["WorkingDirectory"], env=env,
                               stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True).pid
    state["loaded"][plist["Label"]] = {{"pid": pid}}
    finish(0)
if command == "bootout":
    label = args[1].rsplit("/", 1)[-1]
    job = state["loaded"].pop(label, None)
    if job is None:
        finish(3, err="Boot-out failed: 3: No such process")
    if job["pid"] and alive(job["pid"]):
        os.kill(job["pid"], signal.SIGTERM)
        deadline = time.monotonic() + 10
        while alive(job["pid"]) and time.monotonic() < deadline:
            time.sleep(0.05)
    finish(0)
finish(64, err=f"unknown command {{command}}")
'''


def write_fake_launchctl(directory: Path) -> Path:
    path = directory / "launchctl"
    path.write_text(FAKE_LAUNCHCTL.format(python=sys.executable), encoding="utf-8")
    path.chmod(0o755)
    return path


def fake_calls(launchctl: Path) -> list[list[str]]:
    state = launchctl.with_suffix(".json")
    return json.loads(state.read_text())["calls"] if state.exists() else []


class LaunchAgentPlistTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name).resolve() / "state"

    def plist(self, **kwargs):
        environ = {"PATH": "/opt/homebrew/bin:/usr/bin:/bin", "LANG": "en_US.UTF-8", "GITHUB_TOKEN": "ghp_x", "HOME": "/x"}
        return launch_agent_plist(state_dir=self.state, python="/venv/bin/python", environ=environ, **kwargs)

    def test_runs_the_daemon_in_the_foreground_with_its_state_dir(self):
        plist = self.plist(secret_store="file", socket_path=Path("/tmp/d.sock"))
        self.assertEqual(plist["Label"], LABEL)
        self.assertEqual(
            plist["ProgramArguments"],
            ["/venv/bin/python", "-m", "odessus", "daemon", "serve", "--state-dir", str(self.state),
             "--socket", str(Path("/tmp/d.sock").resolve()), "--secret-store", "file"],
        )
        self.assertEqual(plist["WorkingDirectory"], str(self.state))
        self.assertEqual(plist["StandardErrorPath"], str(self.state / "logs" / "odessusd.log"))

    def test_restarts_after_a_crash_but_not_after_a_clean_stop(self):
        plist = self.plist()
        self.assertTrue(plist["RunAtLoad"])
        self.assertEqual(plist["KeepAlive"], {"SuccessfulExit": False})
        self.assertEqual(plist["Umask"], 0o077)

    def test_only_path_and_lang_are_captured(self):
        self.assertEqual(
            self.plist()["EnvironmentVariables"],
            {"PATH": "/opt/homebrew/bin:/usr/bin:/bin", "LANG": "en_US.UTF-8"},
        )

    @unittest.skipUnless(Path("/usr/bin/plutil").exists(), "plutil is macOS-only")
    def test_plist_passes_plutil_lint(self):
        path = Path(self._tmp.name) / "agent.plist"
        path.write_bytes(plistlib.dumps(self.plist()))
        completed = subprocess.run(["/usr/bin/plutil", "-lint", str(path)], capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


class LaunchAgentManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.launchctl = write_fake_launchctl(self.root)
        self.agents = self.root / "LaunchAgents"
        self.manager = LaunchAgentManager(agents_dir=self.agents, uid=501, launchctl=str(self.launchctl))
        self.plist = launch_agent_plist(state_dir=self.root / "state", environ={"PATH": "/usr/bin"})

    def test_install_writes_the_plist_and_bootstraps_it(self):
        status = self.manager.install(self.plist)

        path = self.agents / f"{LABEL}.plist"
        self.assertEqual(plistlib.loads(path.read_bytes()), self.plist)
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        self.assertTrue(status.installed and status.loaded)
        self.assertIn(["bootstrap", "gui/501", str(path)], fake_calls(self.launchctl))
        self.assertEqual((self.root / "state").stat().st_mode & 0o777, 0o700)
        self.assertTrue((self.root / "state" / "logs").is_dir())

    def test_reinstall_boots_out_the_old_job_first(self):
        self.manager.install(self.plist)
        self.manager.install(self.plist)
        commands = [call[0] for call in fake_calls(self.launchctl) if call[0] != "print"]
        self.assertEqual(commands, ["bootstrap", "bootout", "bootstrap"])

    def test_uninstall_boots_out_and_removes_the_plist_but_keeps_state(self):
        self.manager.install(self.plist)
        (self.root / "state" / "control.sqlite").write_text("keep me")

        self.assertEqual(self.manager.uninstall(), {"was_loaded": True, "removed_plist": True})
        status = self.manager.status()
        self.assertFalse(status.installed or status.loaded)
        self.assertTrue((self.root / "state" / "control.sqlite").exists())
        self.assertEqual(self.manager.uninstall(), {"was_loaded": False, "removed_plist": False})

    def test_status_parses_launchctl_print(self):
        runner_output = "gui/501/dev.odessus.daemon = {\n\tstate = running\n\tpid = 731\n\tlast exit code = 0\n}\n"
        manager = LaunchAgentManager(
            agents_dir=self.agents, uid=501, runner=lambda argv, **_: subprocess.CompletedProcess(argv, 0, runner_output, "")
        )
        status = manager.status()
        self.assertEqual((status.state, status.pid, status.last_exit_code), ("running", 731, "0"))

    def test_status_reports_a_signal_death(self):
        # Real launchctl output after `kill -9`: no exit code line, a signal line instead.
        output = "gui/501/dev.odessus.daemon = {\n\tstate = running\n\truns = 2\n\tpid = 44918\n\tlast terminating signal = Killed: 9\n}\n"
        manager = LaunchAgentManager(
            agents_dir=self.agents, uid=501, runner=lambda argv, **_: subprocess.CompletedProcess(argv, 0, output, "")
        )
        status = manager.status()
        self.assertEqual((status.pid, status.last_exit_code, status.last_signal), (44918, None, "Killed: 9"))

    def test_a_busy_bootstrap_is_retried(self):
        codes = iter([113, 5, 5, 0, 0])  # print (not loaded), busy, busy, ok, print

        def runner(argv, **_):
            return subprocess.CompletedProcess(argv, next(codes), "", "Bootstrap failed: 5: Input/output error")

        sleeps = []
        manager = LaunchAgentManager(agents_dir=self.agents, uid=501, runner=runner, sleep=sleeps.append)
        manager.install(self.plist)
        self.assertEqual(len(sleeps), 2)

    def test_a_failed_bootstrap_is_reported(self):
        def runner(argv, **_):
            code = 113 if argv[1] == "print" else 78
            return subprocess.CompletedProcess(argv, code, "", "Bootstrap failed: 78: Function not implemented")

        manager = LaunchAgentManager(agents_dir=self.agents, uid=501, runner=runner)
        with self.assertRaises(LaunchdError) as caught:
            manager.install(self.plist)
        self.assertIn("78", str(caught.exception))

    def test_a_plist_for_another_label_is_refused(self):
        with self.assertRaises(LaunchdError):
            self.manager.install({**self.plist, "Label": "com.example.other"})


@unittest.skipUnless(sys.platform == "darwin", "LaunchAgents are macOS-only")
class LaunchAgentCommandTests(unittest.TestCase):
    """The real CLI, against the stand-in launchctl, which really starts the daemon."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ods-", dir="/tmp")).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.launchctl = write_fake_launchctl(self.root)
        self.state = self.root / "state"
        self.socket_path = self.root / "d.sock"
        self.env = {
            **os.environ,
            LAUNCHCTL_ENV: str(self.launchctl),
            AGENTS_DIR_ENV: str(self.root / "LaunchAgents"),
            "FAKE_LAUNCHD_SPAWN": "1",
        }
        self.addCleanup(self._stop_spawned_daemon)

    def _stop_spawned_daemon(self):
        state = self.launchctl.with_suffix(".json")
        if state.exists():
            for job in json.loads(state.read_text())["loaded"].values():
                if job["pid"]:
                    try:
                        os.kill(job["pid"], signal.SIGKILL)
                    except OSError:
                        pass

    def odessus(self, *args):
        completed = subprocess.run(
            [sys.executable, "-m", "odessus", "daemon", *args, "--json"],
            capture_output=True, text=True, timeout=60, env=self.env,
        )
        return completed.returncode, json.loads(completed.stdout)

    def test_install_starts_the_daemon_and_uninstall_stops_it(self):
        code, installed = self.odessus(
            "install", "--state-dir", str(self.state), "--socket", str(self.socket_path),
            "--secret-store", "file", "--wait", "20",
        )
        self.assertEqual(code, 0, installed)
        self.assertTrue(installed["answering"], (self.state / "logs" / "odessusd.log").read_text())
        self.assertTrue(installed["launchd"]["loaded"])

        code, status = self.odessus("status", "--state-dir", str(self.state), "--socket", str(self.socket_path))
        self.assertEqual(code, 0)
        self.assertEqual(status["status"], "running")
        self.assertEqual(status["launchd"]["state"], "running")
        log = (self.state / "logs" / "odessusd.log").read_text()
        self.assertIn('"event": "ready"', log)

        code, removed = self.odessus("uninstall")
        self.assertEqual((code, removed["status"]), (0, "uninstalled"))
        code, status = self.odessus("status", "--state-dir", str(self.state), "--socket", str(self.socket_path))
        self.assertEqual(code, 2)
        self.assertEqual(status["status"], "unavailable")
        self.assertFalse(status["launchd"]["installed"])
        self.assertIn('"event": "stopped"', (self.state / "logs" / "odessusd.log").read_text())

    def test_install_reports_a_daemon_that_never_answers(self):
        self.env["FAKE_LAUNCHD_SPAWN"] = "0"
        code, installed = self.odessus("install", "--state-dir", str(self.state), "--secret-store", "file", "--wait", "0.5")
        self.assertEqual(code, 2)
        self.assertIs(installed["answering"], False)
        self.odessus("uninstall")


if __name__ == "__main__":
    unittest.main()
