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

class RedactionTests(unittest.TestCase):
    SECRET = "sk-ant-supersecret-value"

    def test_record_event_redacts_secret_in_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = EvidenceWriter(Path(directory), redact=(self.SECRET,))

            writer.record_event(
                "docker_exec_finished",
                {"note": f"used {self.SECRET} during run"},
            )

            raw = writer.events_path.read_text()
            self.assertNotIn(self.SECRET, raw)
            self.assertIn("[REDACTED]", raw)

    def test_write_json_redacts_nested_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = EvidenceWriter(Path(directory), redact=(self.SECRET,))

            path = writer.write_json(
                "result.json",
                {"stdout": f"key={self.SECRET}\n", "nested": {"v": [self.SECRET]}},
            )

            raw = path.read_text()
            self.assertNotIn(self.SECRET, raw)

    def test_writer_without_redact_values_leaves_text_intact(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = EvidenceWriter(Path(directory))

            writer.record_event("x", {"note": self.SECRET})

            self.assertIn(self.SECRET, writer.events_path.read_text())

    def test_write_text_file_scrubs_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            writer = EvidenceWriter(Path(directory), redact=(self.SECRET,))

            destination = writer.write_text_file(
                "stdout.txt", f"token={self.SECRET}\n"
            )

            self.assertNotIn(self.SECRET, destination.read_text())


if __name__ == "__main__":
    unittest.main()
