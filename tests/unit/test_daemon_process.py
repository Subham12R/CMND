"""Acceptance checks against a real `odessus daemon serve` process."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from odessus.daemon.auth import load_operator_key
from odessus.daemon.client import DaemonClient
from odessus.daemon.secret_store import FileSecretStore


def short_tempdir() -> Path:
    return Path(tempfile.mkdtemp(prefix="ods-", dir="/tmp"))


class DaemonProcess:
    def __init__(self, state_dir: Path, socket_path: Path):
        self.state_dir, self.socket_path = state_dir, socket_path
        self.process: subprocess.Popen | None = None
        self.log: list[dict] = []

    def start(self, timeout: float = 15.0) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-m", "odessus", "daemon", "serve",
             "--state-dir", str(self.state_dir), "--socket", str(self.socket_path),
             "--secret-store", "file"],  # tests never touch the login Keychain
            stderr=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            text=True,
        )
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            line = self.process.stderr.readline()
            if not line:
                break
            record = json.loads(line)
            self.log.append(record)
            if record.get("event") == "ready":
                return
        raise RuntimeError(f"daemon did not become ready: {self.log}")

    def kill9(self) -> None:
        self.process.send_signal(signal.SIGKILL)
        self.process.wait(timeout=10)

    def terminate(self) -> int:
        self.process.send_signal(signal.SIGTERM)
        return self.process.wait(timeout=10)

    def cleanup(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=10)


class DaemonProcessTests(unittest.TestCase):
    def setUp(self):
        self.root = short_tempdir()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.state = self.root / "state"
        self.socket_path = self.root / "d.sock"
        self.daemon = DaemonProcess(self.state, self.socket_path)
        self.addCleanup(self.daemon.cleanup)
        self.daemon.start()
        self.key = load_operator_key(FileSecretStore(self.state / "secrets"))

    def client(self):
        client = DaemonClient(self.socket_path, operator_key=self.key)
        self.addCleanup(client.close)
        return client

    def test_state_survives_kill_9_and_receipts_still_deduplicate(self):
        client = self.client()
        register_id = str(uuid.uuid4())
        project = client.command("project.register", {"path": str(self.repo)}, command_id=register_id)["result"]["project"]
        plan = client.command("plan.create", {"project_id": project["id"], "goal": "g"})["result"]
        client.command("plan.approve", {"plan_id": plan["plan"]["id"]})
        before = client.request("snapshot")
        client.close()

        self.daemon.kill9()
        self.assertTrue(self.socket_path.exists())  # stale socket left behind
        self.daemon.start()

        after_client = self.client()
        after = after_client.request("snapshot")
        self.assertEqual(after["snapshot_sequence"], before["snapshot_sequence"])
        self.assertEqual(after["projections"]["plan"], before["projections"]["plan"])
        replay = after_client.command("project.register", {"path": str(self.repo)}, command_id=register_id)
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["result"]["project"], project)

    def test_runs_fail_honestly_without_an_execution_target(self):
        client = self.client()
        project = client.command("project.register", {"path": str(self.repo)})["result"]["project"]
        plan = client.command("plan.create", {"project_id": project["id"], "goal": "g"})["result"]
        client.command("plan.approve", {"plan_id": plan["plan"]["id"]})
        run = client.command(
            "thread.send", {"step_id": plan["steps"][0]["id"], "agent_profile_id": "p", "text": "hi"}
        )["result"]["run"]

        deadline = time.monotonic() + 5
        status = None
        while time.monotonic() < deadline:
            status = client.request("snapshot")["projections"]["run"][run["id"]]["status"]
            if status != "queued":
                break
            time.sleep(0.05)
        self.assertEqual(status, "failed")

    def test_a_vanishing_client_does_not_disturb_others(self):
        doomed = DaemonClient(self.socket_path)
        doomed.subscribe(0, lambda events: None)
        doomed._sock.close()  # abrupt disconnect, no shutdown handshake

        survivor = self.client()
        self.assertEqual(survivor.request("ping")["protocol_version"], 2)
        survivor.command("project.register", {"path": str(self.repo)})

    def test_status_command_and_graceful_stop(self):
        completed = subprocess.run(
            [sys.executable, "-m", "odessus", "daemon", "status",
             "--state-dir", str(self.state), "--socket", str(self.socket_path), "--json"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["status"], "running")

        self.assertEqual(self.daemon.terminate(), 0)
        self.assertFalse(self.socket_path.exists())
        stopped = subprocess.run(
            [sys.executable, "-m", "odessus", "daemon", "status",
             "--state-dir", str(self.state), "--socket", str(self.socket_path), "--json"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(stopped.returncode, 2)
        self.assertEqual(json.loads(stopped.stdout)["status"], "unavailable")

    def test_scheduler_reports_limits_and_real_memory_pressure(self):
        state = self.client().request("scheduler")
        self.assertEqual(state["limits"]["plan"], 1)
        self.assertIn(state["pressure"], {"normal", "warn", "critical"})
        self.assertEqual((state["active"], state["queued"]), ([], []))

    def test_state_files_are_owner_only(self):
        for path in (self.state / "control.sqlite", self.state / "secrets" / "operator-key"):
            with self.subTest(path=path.name):
                self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
