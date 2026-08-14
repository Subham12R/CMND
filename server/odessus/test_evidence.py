import json
import tempfile
import unittest
from pathlib import Path

from odessus.evidence import EvidenceWriter
from odessus.models import (
    BackendKind,
    ExecutionTier,
    PolicyDecision,
)


class EvidenceWriterTests(unittest.TestCase):
    def test_events_are_ordered(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = EvidenceWriter(Path(directory))

            writer.record_event("session_created")
            writer.record_event(
                "backend_started",
                {"backend": "wasmtime"},
            )

            lines = writer.events_path.read_text().splitlines()
            events = [json.loads(line) for line in lines]

            self.assertEqual(events[0]["sequence"], 0)
            self.assertEqual(events[1]["sequence"], 1)
            self.assertEqual(events[1]["kind"], "backend_started")

    def test_dataclass_decision_is_serialized(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = EvidenceWriter(Path(directory))
            decision = PolicyDecision(
                selected_tier=ExecutionTier.TIER1,
                selected_backend=BackendKind.WASMTIME,
                reasons=("safe task",),
            )

            path = writer.write_json("decision.json", decision)
            saved = json.loads(path.read_text())

            self.assertEqual(saved["selected_tier"], "tier1")
            self.assertEqual(saved["selected_backend"], "wasmtime")
            self.assertEqual(saved["reasons"], ["safe task"])


if __name__ == "__main__":
    unittest.main()
