import tempfile
import threading
import unittest
from pathlib import Path

from odessus.daemon.effects import EffectWorker, RunnerUnavailable, TurnOutcome

from test_daemon_bus import Harness, cid


class FakeTurn:
    isolation_mode = "trusted_host"

    def __init__(self, payload, outcome=None, block=False):
        self.payload = payload
        self.process = {"pid": 4242, "pgid": 4242, "started_at": "Mon Oct 27 10:00:00 2026"}
        self._outcome = outcome or TurnOutcome("completed", exit_code=0)
        self._release = threading.Event()
        if not block:
            self._release.set()
        self.interrupted = False

    def wait(self):
        self._release.wait(timeout=10)
        if self.interrupted:
            return TurnOutcome("interrupted", reason="operator interrupt")
        return self._outcome

    def interrupt(self):
        self.interrupted = True
        self._release.set()

    def finish(self):
        self._release.set()


class FakeRunner:
    def __init__(self, *, block=False, outcome=None, unavailable=None):
        self.block = block
        self.outcome = outcome
        self.unavailable = unavailable
        self.turns: list[FakeTurn] = []

    def start(self, payload, *, output=None):
        if self.unavailable:
            raise RunnerUnavailable(self.unavailable)
        turn = FakeTurn(payload, outcome=self.outcome, block=self.block)
        self.turns.append(turn)
        return turn


class EffectWorkerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.h = Harness(Path(self._tmp.name))
        self.addCleanup(self.h.store.close)

    def worker(self, runners, **kwargs):
        return EffectWorker(self.h.store, self.h.bus, runners, **kwargs)

    def test_turn_runs_and_records_started_then_completed(self):
        runner = FakeRunner()
        worker = self.worker({"seatbelt": runner})
        _, step = self.h.approved_step()
        run = self.h.send(step, text="hello").receipt.result["run"]

        worker.drain()

        self.assertEqual(runner.turns[0].payload["text"], "hello")
        run_doc = self.h.store.projection("run", run["id"])
        self.assertEqual(run_doc["status"], "completed")
        self.assertEqual(run_doc["isolation_mode"], "trusted_host")
        types = [event.type for event in self.h.store.events_after(0)]
        self.assertEqual(types[-2:], ["run.started", "run.completed"])
        started = [event for event in self.h.store.events_after(0) if event.type == "run.started"][0]
        self.assertEqual(started.payload["process"]["pgid"], 4242)
        self.assertEqual(self.h.store.effects("pending"), [])

    def test_missing_execution_target_fails_the_run_without_fallback(self):
        trusted = FakeRunner()
        worker = self.worker({"trusted_host": trusted})
        _, step = self.h.approved_step()
        run = self.h.send(step, execution_target="seatbelt").receipt.result["run"]

        worker.drain()

        self.assertEqual(trusted.turns, [])
        self.assertEqual(self.h.store.projection("run", run["id"])["status"], "failed")
        failed = [event for event in self.h.store.events_after(0) if event.type == "run.failed"][0]
        self.assertIn("not available", failed.payload["reason"])

    def test_runner_refusal_fails_the_run_with_its_reason(self):
        worker = self.worker({"seatbelt": FakeRunner(unavailable="sandbox-exec missing")})
        _, step = self.h.approved_step()
        run = self.h.send(step).receipt.result["run"]
        worker.drain()

        failed = [event for event in self.h.store.events_after(0) if event.type == "run.failed"][0]
        self.assertEqual(failed.payload["reason"], "sandbox-exec missing")
        self.assertEqual(self.h.store.projection("run", run["id"])["status"], "failed")

    def test_interrupt_reaches_a_running_turn(self):
        runner = FakeRunner(block=True)
        worker = self.worker({"seatbelt": runner})
        _, step = self.h.approved_step()
        run = self.h.send(step).receipt.result["run"]
        worker.run_once()  # start the turn
        self.assertEqual(self.h.store.projection("run", run["id"])["status"], "running")

        self.h.bus.dispatch("run.interrupt", {"run_id": run["id"]}, cid())
        worker.drain()

        self.assertTrue(runner.turns[0].interrupted)
        self.assertEqual(self.h.store.projection("run", run["id"])["status"], "interrupted")

    def test_interrupt_before_start_retires_the_start_effect(self):
        runner = FakeRunner()
        worker = self.worker({"seatbelt": runner})
        _, step = self.h.approved_step()
        run = self.h.send(step).receipt.result["run"]
        self.h.bus.dispatch("run.interrupt", {"run_id": run["id"]}, cid())

        worker.drain()

        self.assertEqual(runner.turns, [])
        self.assertEqual(self.h.store.projection("run", run["id"])["status"], "interrupted")
        self.assertEqual([effect.status for effect in self.h.store.effects() if effect.kind == "provider.turn.start"], ["retired"])

    def test_capacity_limit_queues_extra_turns(self):
        runner = FakeRunner(block=True)
        worker = self.worker({"seatbelt": runner}, max_active_turns=1)
        _, first_step = self.h.approved_step("first goal")
        _, second_step = self.h.approved_step("second goal")
        self.h.send(first_step)
        self.h.send(second_step)

        worker.run_once()
        worker.run_once()
        self.assertEqual(len(runner.turns), 1)
        self.assertEqual(len(self.h.store.effects("pending")), 1)

        runner.turns[0].finish()
        for _ in range(200):  # wait for the first waiter to free its slot
            if not worker.active_run_ids():
                break
            threading.Event().wait(0.01)
        worker.run_once()
        self.assertEqual(len(runner.turns), 2)
        runner.turns[1].finish()
        worker.drain()

    def test_background_loop_picks_up_new_commands(self):
        runner = FakeRunner()
        worker = self.worker({"seatbelt": runner})
        worker.start()
        self.addCleanup(worker.stop)
        _, step = self.h.approved_step()
        run = self.h.send(step).receipt.result["run"]

        for _ in range(100):
            if self.h.store.projection("run", run["id"])["status"] == "completed":
                break
            threading.Event().wait(0.02)
        self.assertEqual(self.h.store.projection("run", run["id"])["status"], "completed")


if __name__ == "__main__":
    unittest.main()
