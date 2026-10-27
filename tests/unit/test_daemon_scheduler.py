import shutil
import tempfile
import threading
import unittest
import uuid
from pathlib import Path

from odessus.daemon.client import DaemonClient
from odessus.daemon.effects import EffectWorker
from odessus.daemon.rpc import DaemonServer
from odessus.daemon.scheduler import (
    PRESSURE_LEVELS,
    ActiveTurn,
    Scheduler,
    SchedulerLimits,
    system_memory_pressure,
)

from test_daemon_bus import Harness
from test_daemon_effects import FakeRunner


TARGETS = ("seatbelt", "seatbelt_strict", "trusted_host")


class Pressure:
    def __init__(self, level="normal"):
        self.level = level

    def __call__(self):
        return self.level


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.h = Harness(Path(self._tmp.name))
        self.addCleanup(self.h.store.close)
        self.pressure = Pressure()

    def scheduler(self, **limits):
        return Scheduler(self.h.store, SchedulerLimits(**limits), pressure=self.pressure)

    def queue_run(self, target="seatbelt", step=None):
        if step is None:
            _, step = self.h.approved_step()
        return self.h.send(step, execution_target=target).receipt.result

    def active(self, sent, target="seatbelt"):
        return ActiveTurn(sent["run"]["id"], target, sent["thread"]["plan_id"])

    def waiting(self, scheduler, active=(), runnable=TARGETS):
        return [(turn.run_id, turn.waiting_on) for turn in scheduler.queue(active, runnable)]

    def test_turns_start_oldest_first(self):
        first, second = self.queue_run(), self.queue_run()
        scheduler = self.scheduler(global_limit=1)
        self.assertEqual(scheduler.next([], TARGETS).run_id, first["run"]["id"])
        self.assertEqual(
            self.waiting(scheduler),
            [(first["run"]["id"], None), (second["run"]["id"], "global limit of 1 running turns")],
        )

    def test_a_full_target_does_not_block_other_targets(self):
        running = self.queue_run("seatbelt")
        blocked = self.queue_run("seatbelt")
        other = self.queue_run("seatbelt_strict")
        scheduler = self.scheduler(target_limits={"seatbelt": 1, "seatbelt_strict": 1})
        active = [self.active(running)]
        # `running` is still pending in this harness; drop it from the view.
        queue = [item for item in self.waiting(scheduler, active) if item[0] != running["run"]["id"]]

        self.assertEqual(queue, [(blocked["run"]["id"], "seatbelt limit of 1 running turns"), (other["run"]["id"], None)])

    def test_runs_of_one_plan_never_overlap(self):
        _, step = self.h.approved_step()
        first = self.queue_run(step=step)
        second = self.queue_run(step=step)  # a second thread on the same step and plan
        scheduler = self.scheduler()
        self.assertEqual(
            self.waiting(scheduler),
            [(first["run"]["id"], None), (second["run"]["id"], "another run of this plan is active")],
        )

    def test_memory_pressure_halves_then_stops_admission(self):
        runs = [self.queue_run()["run"]["id"] for _ in range(4)]
        scheduler = self.scheduler(global_limit=4)
        self.pressure.level = "warn"
        admitted = [run for run, reason in self.waiting(scheduler) if reason is None]
        self.assertEqual(admitted, runs[:2])
        self.pressure.level = "critical"
        self.assertIsNone(scheduler.next([], TARGETS))
        self.assertTrue(all(reason == "memory pressure is critical" for _, reason in self.waiting(scheduler)))

    def test_a_target_without_a_runner_fails_fast_instead_of_waiting(self):
        busy = self.queue_run("seatbelt")
        orphan = self.queue_run("seatbelt_strict")
        scheduler = self.scheduler(global_limit=1)
        active = [self.active(busy)]
        queue = dict(self.waiting(scheduler, active, runnable=("seatbelt",)))
        self.assertIsNone(queue[orphan["run"]["id"]])  # admitted although the global limit is full

    def test_limits_must_be_positive(self):
        for limits in ({"global_limit": 0}, {"plan_limit": 0}, {"target_limits": {"seatbelt": 0}}):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                SchedulerLimits(**limits)

    def test_system_memory_pressure_reads_a_level(self):
        self.assertIn(system_memory_pressure(), PRESSURE_LEVELS)


class WorkerAdmissionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.h = Harness(Path(self._tmp.name))
        self.addCleanup(self.h.store.close)
        self.pressure = Pressure()
        self.runners = {target: FakeRunner(block=True) for target in ("seatbelt", "seatbelt_strict")}

    def worker(self, **limits):
        scheduler = Scheduler(self.h.store, SchedulerLimits(**limits), pressure=self.pressure)
        worker = EffectWorker(self.h.store, self.h.bus, self.runners, scheduler=scheduler)
        # Teardown runs last-in first: release turns, join their waiters, then the store closes.
        self.addCleanup(worker.stop, interrupt_running=False)
        self.addCleanup(self.release_all)
        return worker

    def release_all(self):
        for runner in self.runners.values():
            for turn in runner.turns:
                turn.finish()

    def status(self, sent):
        return self.h.store.projection("run", sent["run"]["id"])["status"]

    def wait_idle(self, worker, run_id):
        for _ in range(300):
            if run_id not in worker.active_run_ids():
                return
            threading.Event().wait(0.01)
        self.fail("turn did not finish")

    def test_a_plan_runs_one_turn_at_a_time_and_the_next_starts_after(self):
        _, step = self.h.approved_step()
        first = self.h.send(step).receipt.result
        second = self.h.send(step).receipt.result
        worker = self.worker()

        self.assertTrue(worker.run_once())
        self.assertFalse(worker.run_once())  # the second waits on its plan
        self.assertEqual((self.status(first), self.status(second)), ("running", "queued"))

        self.runners["seatbelt"].turns[0].finish()
        self.wait_idle(worker, first["run"]["id"])
        self.assertTrue(worker.run_once())
        self.assertEqual(self.status(second), "running")

    def test_a_later_turn_on_a_free_target_skips_ahead(self):
        sent = [self.h.send(self.h.approved_step()[1], execution_target=target).receipt.result
                for target in ("seatbelt", "seatbelt", "seatbelt_strict")]
        worker = self.worker(target_limits={"seatbelt": 1, "seatbelt_strict": 1})

        while worker.run_once():
            pass
        self.assertEqual([self.status(item) for item in sent], ["running", "queued", "running"])

    def test_critical_pressure_holds_new_turns_until_it_eases(self):
        sent = self.h.send(self.h.approved_step()[1]).receipt.result
        worker = self.worker()
        self.pressure.level = "critical"
        self.assertFalse(worker.run_once())
        self.assertEqual(self.status(sent), "queued")
        self.pressure.level = "normal"
        self.assertTrue(worker.run_once())
        self.assertEqual(self.status(sent), "running")

    def test_interrupts_are_never_held_by_admission(self):
        sent = self.h.send(self.h.approved_step()[1]).receipt.result
        worker = self.worker()
        self.pressure.level = "critical"
        self.h.bus.dispatch("run.interrupt", {"run_id": sent["run"]["id"]}, str(uuid.uuid4()))
        self.assertTrue(worker.run_once())
        self.assertEqual(self.status(sent), "interrupted")

    def test_scheduler_state_is_served_over_rpc(self):
        root = Path(tempfile.mkdtemp(prefix="ods-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        _, step = self.h.approved_step()
        first = self.h.send(step).receipt.result
        second = self.h.send(step).receipt.result
        worker = self.worker()
        worker.run_once()
        server = DaemonServer(
            root / "d.sock", store=self.h.store, bus=self.h.bus, operator_key=b"k" * 32,
            scheduler_state=worker.scheduler_state,
        )
        server.start()
        self.addCleanup(server.stop)

        with DaemonClient(root / "d.sock") as client:
            state = client.request("scheduler")
        self.assertEqual(state["limits"], {"global": 3, "targets": {"seatbelt": 3, "seatbelt_strict": 3, "trusted_host": 2}, "plan": 1})
        self.assertEqual(state["pressure"], "normal")
        self.assertEqual([turn["run_id"] for turn in state["active"]], [first["run"]["id"]])
        self.assertEqual(
            state["queued"],
            [{"run_id": second["run"]["id"], "target": "seatbelt", "plan_id": first["thread"]["plan_id"],
              "waiting_on": "another run of this plan is active"}],
        )


if __name__ == "__main__":
    unittest.main()
