import os
import tempfile
import time
import unittest
from pathlib import Path

from odessus.pty_process import PtyHostProcess


def read_until(process, needle, timeout=5.0):
    deadline = time.monotonic() + timeout
    text = ""
    while time.monotonic() < deadline:
        page = process.read_output(stdout_offset=0, stderr_offset=0, max_bytes=1 << 20)
        text = page.stdout.decode("utf-8", "replace")
        if needle in text:
            return text
        time.sleep(0.05)
    raise AssertionError(f"{needle!r} not in {text!r}")


class PtyProcessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cwd = Path(self._tmp.name)
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(self.cwd)}

    def test_child_sees_a_tty_and_receives_input(self):
        script = 'if [ -t 0 ]; then echo TTY-YES; fi; read line; echo "GOT:$line"'
        process = PtyHostProcess(["/bin/sh", "-c", script], cwd=self.cwd, env=self.env)
        read_until(process, "TTY-YES")
        process.write(b"hello\r")
        read_until(process, "GOT:hello")
        result = process.wait(timeout_seconds=5)
        self.assertEqual(result.status, "completed")
        self.assertEqual(process.input_bytes, 6)
        self.assertIn("GOT:hello", result.stdout)

    def test_resize_reaches_the_child(self):
        script = 'trap "stty size; exit 0" WINCH; echo READY; while :; do sleep 0.05; done'
        process = PtyHostProcess(["/bin/sh", "-c", script], cwd=self.cwd, env=self.env, cols=80, rows=24)
        read_until(process, "READY")
        process.resize(100, 40)
        read_until(process, "40 100")
        process.wait(timeout_seconds=5)

    def test_cancel_stops_the_session(self):
        process = PtyHostProcess(["/bin/sh", "-c", "echo UP; sleep 30"], cwd=self.cwd, env=self.env)
        read_until(process, "UP")
        self.assertTrue(process.cancel())
        result = process.wait(timeout_seconds=5)
        self.assertEqual(result.status, "cancelled")
        with self.assertRaises(ValueError):
            process.write(b"x")

    def test_limits(self):
        with self.assertRaises(ValueError):
            PtyHostProcess(["sh"], cwd=self.cwd, env=self.env)
        process = PtyHostProcess(["/bin/sh", "-c", "sleep 5"], cwd=self.cwd, env=self.env)
        with self.assertRaises(ValueError):
            process.write(b"x" * (8 * 1024 + 1))
        with self.assertRaises(ValueError):
            process.resize(5, 5)
        process.cancel()
        process.wait(timeout_seconds=5)
