import json
import unittest
from contextlib import redirect_stdout
from io import StringIO

from odessus.cli import main


class CliTests(unittest.TestCase):
    def test_microvm_doctor_reports_unavailable_as_json(self):
        output = StringIO()

        with redirect_stdout(output):
            exit_code = main(
                [
                    "microvm",
                    "doctor",
                    "--binary",
                    "/missing/firecracker",
                    "--kernel",
                    "/missing/vmlinux",
                    "--rootfs",
                    "/missing/rootfs.ext4",
                    "--json",
                ]
            )

        report = json.loads(output.getvalue())

        self.assertEqual(exit_code, 2)
        self.assertFalse(report["available"])
        self.assertIn(
            "Firecracker binary is missing",
            report["issues"],
        )


if __name__ == "__main__":
    unittest.main()
