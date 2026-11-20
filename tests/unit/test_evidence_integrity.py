import json
import tempfile
import unittest
from pathlib import Path

from odessus.evidence import REDACTED, EvidenceWriter, verify_evidence
from odessus.host_process import trusted_host_environment
from odessus.workspace import create_workspace, is_secret_file_name


class RedactionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)

    def read_all(self):
        return "".join(path.read_text(encoding="utf-8") for path in self.directory.iterdir())

    def test_secret_that_json_would_escape_is_still_redacted(self):
        secret = 'sk-"quoted"\\back\nslash-é'
        writer = EvidenceWriter(self.directory, redact=(secret,))
        writer.record_event("probe", {"output": f"leak: {secret}", "nested": [{"v": secret}]})
        writer.write_json("result.json", {"stderr": secret})

        text = self.read_all()
        self.assertNotIn("quoted", text)
        self.assertNotIn("back", text)
        self.assertIn(REDACTED, text)

    def test_secret_named_keys_are_redacted_whatever_their_value(self):
        writer = EvidenceWriter(self.directory)
        writer.record_event("config", {"api_key": "unknown-to-scrubber", "token_count": 12, "prompt_digest": "abc"})

        event = json.loads((self.directory / "events.jsonl").read_text())
        self.assertEqual(event["payload"]["api_key"], REDACTED)
        self.assertEqual(event["payload"]["token_count"], 12)
        self.assertEqual(event["payload"]["prompt_digest"], "abc")

    def test_truncation_cannot_leave_a_secret_prefix(self):
        secret = "S" * 40
        writer = EvidenceWriter(self.directory, redact=(secret,))
        writer.write_text_file("stdout.txt", "x" * (100_000 - 10) + secret)

        self.assertNotIn("SSSSS", (self.directory / "stdout.txt").read_text())


class HashChainTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        writer = EvidenceWriter(self.directory)
        writer.record_event("session_created", {"id": "s1"})
        writer.write_json("result.json", {"status": "completed"})
        writer.record_event("cleanup_finished", {"status": "clean"})
        self.head = writer.head

    def test_untouched_evidence_verifies(self):
        report = verify_evidence(self.directory)
        self.assertTrue(report["valid"], report["problems"])
        self.assertEqual(report["events"], 3)
        self.assertEqual(report["artifacts"], 1)
        self.assertEqual(report["head"], self.head)

    def test_editing_an_event_is_detected(self):
        events = self.directory / "events.jsonl"
        events.write_text(events.read_text().replace('"clean"', '"dirty"'))
        report = verify_evidence(self.directory)
        self.assertFalse(report["valid"])
        self.assertTrue(any("does not match its hash" in p for p in report["problems"]))

    def test_deleting_an_event_breaks_the_chain(self):
        events = self.directory / "events.jsonl"
        lines = events.read_text().splitlines()
        events.write_text("\n".join(lines[:1] + lines[2:]) + "\n")
        self.assertFalse(verify_evidence(self.directory)["valid"])

    def test_editing_a_recorded_artifact_is_detected(self):
        (self.directory / "result.json").write_text('{"status": "completed", "edited": true}\n')
        report = verify_evidence(self.directory)
        self.assertFalse(report["valid"])
        self.assertIn("result.json: modified after it was recorded", report["problems"])

    def test_a_second_writer_continues_the_chain(self):
        EvidenceWriter(self.directory).record_event("session_cancelled", {})
        report = verify_evidence(self.directory)
        self.assertTrue(report["valid"], report["problems"])
        self.assertEqual(report["events"], 4)


class WorkspaceSecretTests(unittest.TestCase):
    def test_secret_named_files_never_reach_the_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "repo"
            (source / "config").mkdir(parents=True)
            (source / "app.py").write_text("print(1)\n")
            (source / ".env").write_text("KEY=1\n")
            (source / ".env.example").write_text("KEY=\n")
            (source / "config" / "server.pem").write_text("pem\n")
            (Path(tmp) / "sessions").mkdir()
            snapshot = create_workspace(source, sessions_root=Path(tmp) / "sessions")
            workspace = snapshot.workspace_root

            self.assertTrue((workspace / "app.py").exists())
            self.assertTrue((workspace / ".env.example").exists())
            self.assertFalse((workspace / ".env").exists())
            self.assertFalse((workspace / "config" / "server.pem").exists())

    def test_name_matching(self):
        self.assertTrue(is_secret_file_name("id_ed25519"))
        self.assertTrue(is_secret_file_name(".env.production"))
        self.assertFalse(is_secret_file_name(".env.example"))
        self.assertFalse(is_secret_file_name("keys.py"))


class TrustedHostEnvironmentTests(unittest.TestCase):
    def test_only_allowlisted_names_pass(self):
        env = trusted_host_environment({
            "HOME": "/Users/x", "USER": "x", "PATH": "/bin",
            "OPENAI_API_KEY": "sk", "AWS_SECRET_ACCESS_KEY": "a", "GITHUB_TOKEN": "g",
        })
        self.assertEqual(env, {"HOME": "/Users/x", "USER": "x", "PATH": "/bin"})

    def test_operator_can_extend_by_name(self):
        env = trusted_host_environment({
            "HOME": "/h", "OPENAI_API_KEY": "sk",
            "ODESSUS_TRUSTED_HOST_ENV_ALLOW": "OPENAI_API_KEY, ",
        })
        self.assertEqual(env, {"HOME": "/h", "OPENAI_API_KEY": "sk"})


class CliTests(unittest.TestCase):
    def test_evidence_verify_exit_codes(self):
        from odessus.cli import EXIT_FAILED, EXIT_OK, main

        with tempfile.TemporaryDirectory() as tmp:
            evidence = Path(tmp) / "evidence"
            writer = EvidenceWriter(evidence)
            writer.record_event("session_created", {})
            self.assertEqual(main(["evidence", "verify", tmp, "--json"]), EXIT_OK)
            (evidence / "events.jsonl").write_text('{"kind":"forged"}\n')
            self.assertEqual(main(["evidence", "verify", tmp, "--json"]), EXIT_FAILED)

    def test_doctor_readiness_only_counts_required_failures(self):
        from odessus.doctor import Check, ready, run_checks

        def optional_fail():
            return Check("docker", "fail", "down")

        def required_ok():
            return Check("python", "ok", "3.13", required=True)

        def broken():
            raise RuntimeError("boom")

        results = run_checks((optional_fail, required_ok, broken))
        self.assertTrue(ready(results[:2]))
        self.assertEqual(results[2].status, "fail")
