import sys
import tempfile
import time
import unittest
from pathlib import Path

from odessus.host_process import HostProcessSupervisor


class HostProcessSupervisorTests(unittest.TestCase):
    def test_run_uses_workspace_cwd_and_captures_bounded_output(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            supervisor = HostProcessSupervisor(max_output_bytes=100)

            result = supervisor.run(
                (sys.executable, "-c", "import os; print(os.getcwd())"),
                cwd=workspace,
                timeout_seconds=2,
            )

            self.assertEqual(result.status, "completed")
            self.assertEqual(result.exit_code, 0)
            self.assertEqual(result.stdout.strip(), str(workspace))
            self.assertFalse(result.output_truncated)

    def test_running_process_exposes_bounded_incremental_output(self):
        with tempfile.TemporaryDirectory() as directory:
            supervisor = HostProcessSupervisor(max_output_bytes=8)
            running = supervisor.start(
                (
                    sys.executable,
                    "-c",
                    "import sys, time; print('first', flush=True); time.sleep(.5); print('second', flush=True)",
                ),
                cwd=Path(directory).resolve(),
            )

            deadline = time.monotonic() + 1
            first = None
            while time.monotonic() < deadline:
                first = running.read_output(
                    stdout_offset=0,
                    stderr_offset=0,
                    max_bytes=100,
                )
                if first.stdout:
                    break
                time.sleep(0.01)

            result = running.wait(timeout_seconds=2)
            output = running.read_output(
                stdout_offset=0,
                stderr_offset=0,
                max_bytes=100,
            )

            self.assertEqual(result.status, "completed")
            self.assertIn(b"first", first.stdout)
            next_page = running.read_output(
                stdout_offset=first.stdout_cursor,
                stderr_offset=first.stderr_cursor,
                max_bytes=100,
            )
            self.assertIn(b"second", next_page.stdout)
            self.assertLessEqual(len(output.stdout), 8)
            self.assertTrue(output.output_truncated)
            self.assertEqual(output.stdout_cursor, len(b"first\nsecond\n"))

    def test_started_process_can_be_cancelled_without_its_terminal(self):
        with tempfile.TemporaryDirectory() as directory:
            supervisor = HostProcessSupervisor(termination_grace_seconds=0.1)
            running = supervisor.start(
                (sys.executable, "-c", "import time; time.sleep(10)"),
                cwd=Path(directory).resolve(),
            )

            self.assertGreater(running.process_id, 0)
            running.cancel()
            result = running.wait(timeout_seconds=2)

            self.assertEqual(result.status, "cancelled")
            self.assertEqual(result.process_id, running.process_id)

    def test_timeout_terminates_process_group_and_is_visible(self):
        with tempfile.TemporaryDirectory() as directory:
            supervisor = HostProcessSupervisor(termination_grace_seconds=0.1)

            result = supervisor.run(
                (sys.executable, "-c", "import time; time.sleep(10)"),
                cwd=Path(directory).resolve(),
                timeout_seconds=0.05,
            )

            self.assertEqual(result.status, "timed_out")
            self.assertIsNone(result.exit_code)

    def test_output_is_truncated_at_configured_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            result = HostProcessSupervisor(max_output_bytes=8).run(
                (sys.executable, "-c", "print('abcdefghijklmnop')"),
                cwd=Path(directory).resolve(),
                timeout_seconds=2,
            )

            self.assertTrue(result.output_truncated)
            self.assertLessEqual(len(result.stdout.encode()), 8)


if __name__ == "__main__":
    unittest.main()
