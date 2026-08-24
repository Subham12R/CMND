import json
import unittest
from pathlib import Path

from odessus.models import FileSystemAccess, NetworkAccess
from odessus.tasks import TaskValidationError, load_task


FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"


class LoadTaskTests(unittest.TestCase):
    def test_load_task_parses_enums_and_defaults(self):
        task = load_task(FIXTURES / "tasks" / "read_only.json")

        self.assertEqual(task.filesystem, FileSystemAccess.READ_ONLY)
        self.assertEqual(task.network, NetworkAccess.NONE)
        self.assertFalse(task.shell)
        self.assertEqual(task.max_duration_seconds, 30)

    def test_load_task_rejects_unknown_key_with_named_error(self):
        with self.assertRaises(TaskValidationError) as ctx:
            load_task(FIXTURES / "tasks" / "unknown_key.json")

        self.assertIn("unsupported_keys", str(ctx.exception))
        self.assertIn("sudo", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
