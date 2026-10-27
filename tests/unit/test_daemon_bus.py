import json
import tempfile
import unittest
import uuid
from itertools import count
from pathlib import Path

from odessus.daemon.bus import CommandBus, effect_result_command_id, load_method_kinds
from odessus.daemon.domain import INTERNAL_COMMANDS, PUBLIC_COMMANDS, DomainError
from odessus.daemon.store import ControlStore


CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"


def cid() -> str:
    return str(uuid.uuid4())


class Harness:
    def __init__(self, root: Path):
        self.root = root
        self.repo = root / "repo"
        self.repo.mkdir(exist_ok=True)
        self.store = ControlStore(root / "control.sqlite")
        ticks = count(1)
        self.bus = CommandBus(
            self.store,
            clock=lambda: f"2026-10-27T10:00:{next(ticks) % 60:02d}Z",
        )

    def approved_step(self, goal="Add a --version flag"):
        project = self.bus.dispatch("project.register", {"path": str(self.repo)}, cid()).receipt.result["project"]
        created = self.bus.dispatch("plan.create", {"project_id": project["id"], "goal": goal}, cid()).receipt.result
        self.bus.dispatch("plan.approve", {"plan_id": created["plan"]["id"]}, cid())
        return created["plan"], created["steps"][0]

    def send(self, step, text="go", **extra):
        params = {"step_id": step["id"], "agent_profile_id": str(uuid.uuid4()), "text": text, "driver": "agy", **extra}
        return self.bus.dispatch("thread.send", params, cid())


class CommandBusTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.h = Harness(Path(self._tmp.name))
        self.addCleanup(self.h.store.close)

    def test_every_public_command_is_in_the_contract_registry(self):
        kinds = load_method_kinds()
        for method in PUBLIC_COMMANDS:
            with self.subTest(method=method):
                self.assertIn(method, kinds)
        self.assertEqual(kinds["plan.approve"], "operator")
        self.assertEqual(kinds["thread.send"], "command")
        self.assertTrue(set(INTERNAL_COMMANDS).isdisjoint(kinds))

    def test_full_flow_produces_ordered_events_and_an_outbox_effect(self):
        plan, step = self.h.approved_step()
        result = self.h.send(step, text="Implement it").receipt.result

        types = [event.type for event in self.h.store.events_after(0)]
        self.assertEqual(
            types,
            ["project.registered", "plan.created", "step.created", "plan.approved", "thread.created", "run.queued"],
        )
        sequences = [event.sequence for event in self.h.store.events_after(0)]
        self.assertEqual(sequences, sorted(sequences))
        self.assertEqual(len(set(sequences)), len(sequences))

        effects = self.h.store.effects("pending")
        self.assertEqual([effect.kind for effect in effects], ["provider.turn.start"])
        self.assertEqual(effects[0].payload["run_id"], result["run"]["id"])
        self.assertEqual(effects[0].payload["text"], "Implement it")
        self.assertEqual(self.h.store.projection("plan", plan["id"])["status"], "running")

    def test_duplicate_command_id_replays_the_receipt_without_new_events(self):
        project_cmd = cid()
        first = self.h.bus.dispatch("project.register", {"path": str(self.h.repo)}, project_cmd)
        second = self.h.bus.dispatch("project.register", {"path": str(self.h.repo)}, project_cmd)

        self.assertFalse(first.replayed)
        self.assertTrue(second.replayed)
        self.assertEqual(second.receipt.result, first.receipt.result)
        self.assertEqual(second.events, [])
        self.assertEqual(len(self.h.store.events_after(0)), 1)

    def test_receipts_survive_a_restart(self):
        command = cid()
        self.h.bus.dispatch("project.register", {"path": str(self.h.repo)}, command)
        self.h.store.close()
        reopened = ControlStore(self.h.root / "control.sqlite")
        self.addCleanup(reopened.close)

        replay = CommandBus(reopened).dispatch("project.register", {"path": str(self.h.repo)}, command)
        self.assertTrue(replay.replayed)
        self.assertEqual(len(reopened.events_after(0)), 1)

    def test_reusing_a_command_id_for_another_method_is_rejected(self):
        command = cid()
        self.h.bus.dispatch("project.register", {"path": str(self.h.repo)}, command)
        with self.assertRaises(DomainError) as caught:
            self.h.bus.dispatch("plan.approve", {"plan_id": "x"}, command)
        self.assertEqual(caught.exception.code, "command_id_reused")

    def test_rejected_commands_commit_nothing(self):
        project = self.h.bus.dispatch("project.register", {"path": str(self.h.repo)}, cid()).receipt.result["project"]
        created = self.h.bus.dispatch("plan.create", {"project_id": project["id"], "goal": "x"}, cid()).receipt.result
        before = self.h.store.last_sequence()

        with self.assertRaises(DomainError) as caught:
            self.h.send(created["steps"][0])
        self.assertEqual(caught.exception.code, "invalid_state")
        self.assertEqual(self.h.store.last_sequence(), before)
        self.assertEqual(self.h.store.effects(), [])

    def test_one_active_run_per_thread(self):
        _, step = self.h.approved_step()
        thread = self.h.send(step).receipt.result["thread"]
        with self.assertRaises(DomainError) as caught:
            self.h.bus.dispatch("thread.send", {"thread_id": thread["id"], "text": "again"}, cid())
        self.assertEqual(caught.exception.code, "run_active")

    def test_effect_results_finish_the_run_and_are_idempotent(self):
        _, step = self.h.approved_step()
        sent = self.h.send(step).receipt.result
        run_id, thread_id = sent["run"]["id"], sent["thread"]["id"]
        effect = self.h.store.effects("pending")[0]

        self.h.bus.dispatch_internal(
            "run.started", {"run_id": run_id, "isolation_mode": "trusted_host"},
            effect_result_command_id(effect.effect_id, "started"),
        )
        finished_id = effect_result_command_id(effect.effect_id, "finished")
        self.h.bus.dispatch_internal("run.finished", {"run_id": run_id, "status": "completed", "exit_code": 0}, finished_id)
        replay = self.h.bus.dispatch_internal("run.finished", {"run_id": run_id, "status": "completed"}, finished_id)

        self.assertTrue(replay.replayed)
        self.assertEqual(self.h.store.projection("run", run_id)["status"], "completed")
        self.assertEqual(self.h.store.projection("thread", thread_id)["status"], "idle")
        # A follow-up message on the same thread starts run 2.
        follow_up = self.h.bus.dispatch("thread.send", {"thread_id": thread_id, "text": "next"}, cid()).receipt.result
        self.assertEqual(follow_up["run"]["ordinal"], 2)

    def test_listeners_see_committed_events_in_order(self):
        seen = []
        self.h.bus.subscribe(lambda events: seen.extend(event.sequence for event in events))
        self.h.approved_step()
        self.assertEqual(seen, [event.sequence for event in self.h.store.events_after(0)])

    def test_snapshot_and_cursor_have_no_gap(self):
        _, step = self.h.approved_step()
        snapshot = self.h.store.snapshot()
        self.h.send(step)

        later = self.h.store.events_after(snapshot.sequence)
        self.assertEqual(later[0].sequence, snapshot.sequence + 1)
        self.assertEqual([event.type for event in later], ["thread.created", "run.queued"])

    def test_projections_and_events_match_the_contracts(self):
        try:
            import jsonschema
            from referencing import Registry, Resource
        except ImportError:
            self.skipTest("jsonschema not installed")
        schemas = {
            path.name: json.loads(path.read_text()) for path in CONTRACTS.rglob("*.schema.json")
        }
        registry = Registry().with_resources(
            (schema["$id"], Resource.from_contents(schema)) for schema in schemas.values()
        )

        def check(schema_name, document):
            validator = jsonschema.Draft202012Validator(schemas[schema_name], registry=registry)
            errors = [error.message for error in validator.iter_errors(document)]
            self.assertEqual(errors, [], f"{schema_name}: {document}")

        _, step = self.h.approved_step()
        self.h.send(step)
        snapshot = self.h.store.snapshot().projections
        for kind in ("plan", "step", "thread", "run"):
            for document in snapshot[kind].values():
                check(f"{kind}.schema.json", document)
        for event in self.h.store.events_after(0):
            check("event-envelope.schema.json", event.to_document())


if __name__ == "__main__":
    unittest.main()
