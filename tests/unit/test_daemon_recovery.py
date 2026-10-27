import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from odessus.daemon.bus import CommandBus
from odessus.daemon.effects import EffectWorker
from odessus.daemon.recovery import RESTART_REASON, SystemProcessInspector, recover
from odessus.daemon.store import ControlStore

from test_daemon_bus import Harness
from test_daemon_effects import FakeRunner


class _Dead:
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class FakeInspector:
    def __init__(self, same=True):
        self.same = same
        self.checked = []
        self.terminated = []

    def is_same_process(self, pid, started_at):
        self.checked.append((pid, started_at))
        return self.same

    def terminate_group(self, pgid):
        self.terminated.append(pgid)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.h = Harness(Path(self._tmp.name))

    def crash_mid_run(self):
        """Start a turn, then abandon the worker as if the daemon was killed."""
        runner = FakeRunner(block=True)
        worker = EffectWorker(self.h.store, self.h.bus, {"seatbelt": runner})
        _, step = self.h.approved_step()
        sent = self.h.send(step).receipt.result
        worker.run_once()
        self.assertEqual(self.h.store.projection("run", sent["run"]["id"])["status"], "running")
        # The daemon dies: its waiter thread can never report again.
        worker._bus = worker._store = _Dead()
        self.h.store.close()
        store = ControlStore(self.h.root / "control.sqlite")
        self.addCleanup(store.close)
        self.addCleanup(runner.turns[0].finish)
        return store, CommandBus(store), sent

    def test_in_flight_run_is_interrupted_and_its_process_group_terminated(self):
        store, bus, sent = self.crash_mid_run()
        inspector = FakeInspector(same=True)

        report = recover(store, bus, inspector=inspector)

        self.assertEqual(report.interrupted_runs, [sent["run"]["id"]])
        self.assertEqual(inspector.checked, [(4242, "Mon Oct 27 10:00:00 2026")])
        self.assertEqual(inspector.terminated, [4242])
        run = store.projection("run", sent["run"]["id"])
        self.assertEqual(run["status"], "interrupted")
        self.assertEqual(store.projection("thread", sent["thread"]["id"])["status"], "idle")
        event = [e for e in store.events_after(0) if e.type == "run.interrupted"][0]
        self.assertEqual(event.payload["reason"], RESTART_REASON)
        self.assertEqual([effect.status for effect in store.effects()], ["retired"])

    def test_a_reused_pid_is_never_signalled(self):
        store, bus, sent = self.crash_mid_run()
        inspector = FakeInspector(same=False)

        recover(store, bus, inspector=inspector)

        self.assertEqual(inspector.terminated, [])
        self.assertEqual(store.projection("run", sent["run"]["id"])["status"], "interrupted")

    def test_recovery_is_idempotent(self):
        store, bus, sent = self.crash_mid_run()
        recover(store, bus, inspector=FakeInspector())
        events = len(store.events_after(0))

        second = recover(store, bus, inspector=FakeInspector())

        self.assertEqual(second.interrupted_runs, [])
        self.assertEqual(len(store.events_after(0)), events)

    def test_pending_work_survives_and_runs_after_recovery(self):
        _, step = self.h.approved_step()
        run = self.h.send(step).receipt.result["run"]
        self.h.store.close()
        store = ControlStore(self.h.root / "control.sqlite")
        self.addCleanup(store.close)
        bus = CommandBus(store)

        report = recover(store, bus, inspector=FakeInspector())
        runner = FakeRunner()
        EffectWorker(store, bus, {"seatbelt": runner}).drain()

        self.assertEqual(report.interrupted_runs, [])
        self.assertEqual(len(runner.turns), 1)
        self.assertEqual(store.projection("run", run["id"])["status"], "completed")


class SystemProcessInspectorTests(unittest.TestCase):
    def test_identity_and_group_termination_of_a_real_process(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True
        )
        self.addCleanup(lambda: child.poll() is None and child.kill())
        inspector = SystemProcessInspector(grace_seconds=2.0)
        for _ in range(50):
            started = inspector.start_time(child.pid)
            if started:
                break
            time.sleep(0.02)

        self.assertTrue(inspector.is_same_process(child.pid, started))
        self.assertFalse(inspector.is_same_process(child.pid, "Thu Jan  1 00:00:00 1970"))
        inspector.terminate_group(os.getpgid(child.pid))
        self.assertEqual(child.wait(timeout=5), -signal.SIGTERM)


if __name__ == "__main__":
    unittest.main()
