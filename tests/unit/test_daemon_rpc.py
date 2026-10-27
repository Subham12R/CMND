import shutil
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from odessus.daemon.auth import load_or_create_operator_key
from odessus.daemon.bus import CommandBus
from odessus.daemon.client import DaemonClient, RpcCallError
from odessus.daemon.rpc import OPERATOR_PROOF_REQUIRED, DaemonServer
from odessus.daemon.secret_store import FileSecretStore
from odessus.daemon.store import ControlStore


def short_tempdir() -> Path:
    # macOS caps Unix socket paths at 104 bytes; the default TMPDIR can be longer.
    return Path(tempfile.mkdtemp(prefix="ods-", dir="/tmp"))


class RpcTests(unittest.TestCase):
    def setUp(self):
        self.root = short_tempdir()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.store = ControlStore(self.root / "state" / "control.sqlite")
        self.addCleanup(self.store.close)
        self.bus = CommandBus(self.store)
        self.key = load_or_create_operator_key(FileSecretStore(self.root / "state" / "secrets"))
        self.socket_path = self.root / "run" / "d.sock"
        self.server = DaemonServer(self.socket_path, store=self.store, bus=self.bus, operator_key=self.key)
        self.server.start()
        self.addCleanup(self.server.stop)

    def client(self, *, operator=True):
        client = DaemonClient(self.socket_path, operator_key=self.key if operator else None)
        self.addCleanup(client.close)
        return client

    def approved_step(self, client):
        project = client.command("project.register", {"path": str(self.repo)})["result"]["project"]
        created = client.command("plan.create", {"project_id": project["id"], "goal": "goal"})["result"]
        client.command("plan.approve", {"plan_id": created["plan"]["id"]})
        return created["steps"][0]

    def test_socket_is_owner_only(self):
        self.assertEqual(self.socket_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.socket_path.parent.stat().st_mode & 0o777, 0o700)

    def test_ping_and_snapshot(self):
        client = self.client()
        self.assertEqual(client.request("ping")["protocol_version"], 2)
        self.approved_step(client)
        snapshot = client.request("snapshot")
        self.assertEqual(snapshot["snapshot_sequence"], self.store.last_sequence())
        self.assertEqual(len(snapshot["projections"]["plan"]), 1)

    def test_operator_methods_need_a_valid_proof(self):
        client = self.client(operator=False)
        project = client.command("project.register", {"path": str(self.repo)})["result"]["project"]
        plan = client.command("plan.create", {"project_id": project["id"], "goal": "g"})["result"]["plan"]

        with self.assertRaises(RpcCallError) as caught:
            client.command("plan.approve", {"plan_id": plan["id"]})
        self.assertEqual(caught.exception.code, OPERATOR_PROOF_REQUIRED)

        with self.assertRaises(RpcCallError) as caught:
            client.request(
                "plan.approve",
                {"plan_id": plan["id"], "command_id": "00000000-0000-4000-8000-000000000001", "operator_proof": "hmac-sha256:00"},
            )
        self.assertEqual(caught.exception.code, OPERATOR_PROOF_REQUIRED)
        self.assertEqual(self.store.projection("plan", plan["id"])["status"], "draft")

        operator = self.client(operator=True)
        operator.command("plan.approve", {"plan_id": plan["id"]})
        self.assertEqual(self.store.projection("plan", plan["id"])["status"], "approved")

    def test_internal_commands_are_not_reachable_over_rpc(self):
        client = self.client()
        with self.assertRaises(RpcCallError) as caught:
            client.command("run.finished", {"run_id": "x", "status": "completed"})
        self.assertEqual(caught.exception.code, -32601)

    def test_domain_errors_carry_their_code(self):
        client = self.client()
        with self.assertRaises(RpcCallError) as caught:
            client.command("plan.approve", {"plan_id": "missing"})
        self.assertEqual(caught.exception.data["code"], "not_found")

    def test_retried_command_replays_its_receipt(self):
        client = self.client()
        command_id = "0b8f6a2e-6a77-4d46-9b8e-6c8d7f1f2a10"
        first = client.command("project.register", {"path": str(self.repo)}, command_id=command_id)
        second = client.command("project.register", {"path": str(self.repo)}, command_id=command_id)
        self.assertFalse(first["replayed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(first["result"], second["result"])

    def _collect(self, client, cursor):
        received, done = [], threading.Event()

        def on_events(events):
            received.extend(event["sequence"] for event in events)
            done.set()

        client.subscribe(cursor, on_events)
        return received

    def _wait_for(self, received, count, timeout=5.0):
        deadline = time.monotonic() + timeout
        while len(received) < count and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_subscription_backfills_then_streams_live_events_in_order(self):
        writer = self.client()
        step = self.approved_step(writer)
        backlog = self.store.last_sequence()

        received = self._collect(self.client(), 0)
        self._wait_for(received, backlog)
        writer.command("thread.send", {"step_id": step["id"], "agent_profile_id": "p", "text": "go"})
        self._wait_for(received, self.store.last_sequence())

        self.assertEqual(received, list(range(1, self.store.last_sequence() + 1)))

    def test_concurrent_writers_never_cause_gaps_or_duplicates(self):
        received = self._collect(self.client(), 0)
        repos = []
        for index in range(12):
            repo = self.root / f"r{index}"
            repo.mkdir()
            repos.append(repo)

        def register(repo):
            with DaemonClient(self.socket_path) as client:
                client.command("project.register", {"path": str(repo)})

        threads = [threading.Thread(target=register, args=(repo,)) for repo in repos]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self._wait_for(received, 12)

        self.assertEqual(received, list(range(1, 13)))

    def test_reconnecting_from_a_cursor_resumes_exactly(self):
        writer = self.client()
        self.approved_step(writer)
        first = DaemonClient(self.socket_path)
        received = self._collect(first, 0)
        self._wait_for(received, self.store.last_sequence())
        cursor = received[-1]
        first.close()  # client goes away mid-stream

        other_repo = self.root / "other"
        other_repo.mkdir()
        writer.command("project.register", {"path": str(other_repo)})
        resumed = self._collect(self.client(), cursor)
        self._wait_for(resumed, 1)

        self.assertEqual(resumed, [cursor + 1])

    def test_second_server_refuses_a_live_socket_and_replaces_a_stale_one(self):
        duplicate = DaemonServer(self.socket_path, store=self.store, bus=self.bus, operator_key=self.key)
        with self.assertRaises(RuntimeError):
            duplicate.start()

        stale_path = self.root / "run" / "stale.sock"
        stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        stale.bind(str(stale_path))
        stale.close()  # leaves the file behind with nothing listening
        replacement = DaemonServer(stale_path, store=self.store, bus=self.bus, operator_key=self.key)
        replacement.start()
        self.addCleanup(replacement.stop)
        with DaemonClient(stale_path) as client:
            self.assertEqual(client.request("ping")["protocol_version"], 2)


if __name__ == "__main__":
    unittest.main()
