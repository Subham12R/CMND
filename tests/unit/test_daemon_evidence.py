import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path

from odessus.daemon.evidence import REDACTED, RunEvidence, redact


class Collector:
    def __init__(self):
        self.events = []
        self.lock = threading.Lock()

    def __call__(self, stream, offset, length, text, truncated):
        with self.lock:
            self.events.append((stream, offset, length, text, truncated))

    def texts(self, stream="stdout"):
        with self.lock:
            return [event[3] for event in self.events if event[0] == stream]

    def wait_for(self, count, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                if len(self.events) >= count:
                    return
            time.sleep(0.01)
        raise AssertionError(f"expected {count} events, got {self.events}")


class RunEvidenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.run_dir = Path(self._tmp.name) / "runs" / "r1"
        self.report = Collector()

    def evidence(self, **options):
        options.setdefault("flush_interval", 0.02)
        options.setdefault("partial_after", 0.2)
        evidence = RunEvidence(self.run_dir, self.report, **options)
        self.addCleanup(evidence.close)
        return evidence

    def log(self, stream="stdout"):
        return (self.run_dir / f"{stream}.log").read_bytes()

    def test_output_reaches_the_log_file_before_the_turn_ends(self):
        evidence = self.evidence()
        evidence.write("stdout", b"partial progress")
        self.assertEqual(self.log(), b"partial progress")  # nothing waits for close()

    def test_events_carry_whole_lines_then_a_stale_partial_line(self):
        evidence = self.evidence()
        evidence.write("stdout", b"one\ntw")
        self.report.wait_for(1)
        self.assertEqual(self.report.events[0], ("stdout", 0, 4, "one\n", False))
        self.report.wait_for(2)  # "tw" goes out once it has waited partial_after
        self.assertEqual(self.report.events[1], ("stdout", 4, 2, "tw", False))

    def test_a_large_chunk_is_reported_without_waiting(self):
        evidence = self.evidence(flush_interval=60, flush_bytes=8)
        evidence.write("stderr", b"0123456789")
        self.assertEqual(self.report.events, [("stderr", 0, 10, "0123456789", False)])

    def test_close_reports_the_rest_and_offsets_tile_the_file(self):
        evidence = self.evidence(flush_interval=60)
        for chunk in (b"a\n", b"bb", b"\nccc"):
            evidence.write("stdout", chunk)
        evidence.write("stderr", b"warn")
        evidence.close()

        for stream in ("stdout", "stderr"):
            with self.subTest(stream=stream):
                events = [event for event in self.report.events if event[0] == stream]
                position = 0
                for _, offset, length, _, _ in events:
                    self.assertEqual(offset, position)
                    position += length
                self.assertEqual(position, len(self.log(stream)))
        self.assertEqual("".join(self.report.texts()), "a\nbb\nccc")

    def test_utf8_split_across_chunks_decodes_cleanly(self):
        evidence = self.evidence(flush_interval=60, flush_bytes=1)
        euro = "€\n".encode()
        evidence.write("stdout", euro[:2])
        evidence.write("stdout", euro[2:])
        evidence.close()
        self.assertEqual("".join(self.report.texts()), "€\n")

    def test_secrets_are_redacted_in_events_but_kept_in_the_owner_only_log(self):
        evidence = self.evidence()
        line = b"using sk-ant-api03-abcdefghijklmnop and ghp_abcdefghijklmnopqrstuvwxyz\n"
        evidence.write("stdout", line)
        evidence.close()
        text = "".join(self.report.texts())
        self.assertNotIn("sk-ant-", text)
        self.assertNotIn("ghp_", text)
        self.assertEqual(text.count(REDACTED), 2)
        self.assertEqual(self.log(), line)
        self.assertEqual(stat.S_IMODE((self.run_dir / "stdout.log").stat().st_mode), 0o600)

    def test_event_budget_ends_with_one_truncation_event(self):
        evidence = self.evidence(flush_interval=60, flush_bytes=1, event_budget=10)
        for _ in range(5):
            evidence.write("stdout", b"line-\n")
        evidence.close()
        *carried, last = self.report.events
        self.assertTrue(all(not event[4] for event in carried))
        self.assertEqual(last[3:], ("", True))
        self.assertEqual(len(self.log()), 30)  # the file still has everything

    def test_log_files_are_capped(self):
        evidence = self.evidence(file_cap=5)
        evidence.write("stdout", b"0123456789")
        self.assertEqual(self.log(), b"01234")
        self.assertTrue(evidence.file_truncated)

    def test_without_a_reporter_only_files_are_written(self):
        evidence = RunEvidence(self.run_dir)
        evidence.write("stdout", b"x\n")
        evidence.close()
        self.assertEqual(self.log(), b"x\n")
        evidence.write("stdout", b"after close")  # ignored, never raises
        self.assertEqual(self.log(), b"x\n")


class RedactTests(unittest.TestCase):
    def test_known_token_shapes(self):
        samples = [
            "sk-ant-api03-AAAAAAAAAAAA",
            "sk-proj-" + "a" * 24,
            "github_pat_" + "a" * 22,
            "xoxb-1234567890-abc",
            "AKIAABCDEFGHIJKLMNOP",
            "AIza" + "a" * 35,
            "-----BEGIN RSA PRIVATE KEY-----",
        ]
        for sample in samples:
            with self.subTest(sample=sample[:12]):
                self.assertEqual(redact(f"x {sample} y"), f"x {REDACTED} y")

    def test_ordinary_text_is_untouched(self):
        text = "sk-learn is fine; task-ant-farm; AKIA is short"
        self.assertEqual(redact(text), text)


if __name__ == "__main__":
    unittest.main()
