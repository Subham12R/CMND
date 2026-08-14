import tempfile
import unittest
from pathlib import Path

from odessus.workspace import (
    WorkspacePathError,
    create_workspace,
    resolve_workspace_path,
)


class WorkspaceTests(unittest.TestCase):
    def test_workspace_copy_has_same_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            source.mkdir()
            (source / "main.py").write_text("print('safe')\n")

            snapshot = create_workspace(source)

            try:
                self.assertEqual(
                    snapshot.source_hash,
                    snapshot.workspace_hash,
                )
                self.assertEqual(
                    (snapshot.workspace_root / "main.py").read_text(),
                    "print('safe')\n",
                )
            finally:
                snapshot.cleanup()

    def test_workspace_changes_do_not_change_source(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            source.mkdir()
            source_file = source / "config.json"
            source_file.write_text('{"safe": true}\n')

            snapshot = create_workspace(source)

            try:
                copied_file = snapshot.workspace_root / "config.json"
                copied_file.write_text('{"safe": false}\n')

                self.assertEqual(
                    source_file.read_text(),
                    '{"safe": true}\n',
                )
            finally:
                snapshot.cleanup()

    def test_path_escape_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source"
            source.mkdir()
            snapshot = create_workspace(source)

            try:
                with self.assertRaises(WorkspacePathError):
                    resolve_workspace_path(
                        snapshot.workspace_root,
                        "../outside.txt",
                    )
            finally:
                snapshot.cleanup()


if __name__ == "__main__":
    unittest.main()

