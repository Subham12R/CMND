import tempfile
import unittest
from pathlib import Path
import json
from odessus.profile import profile_repository


class RepositoryProfileTests(unittest.TestCase):
    def test_detects_manifest_capabilities(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            (root / "package.json").write_text(
                json.dumps(
                    {
                        "scripts": {
                            "test": "vitest run",
                        },
                        "dependencies": {
                            "better-sqlite3": "^11.0.0",
                        },
                    }
                )
            )
            (root / "package-lock.json").write_text("{}")
            (root / "Dockerfile").write_text("FROM python:3.11\n")

            profile = profile_repository(root)

            self.assertEqual(profile.package_manager, "npm")
            self.assertEqual(profile.test_runner, "vitest")
            self.assertTrue(profile.native_dependencies)
            self.assertTrue(profile.docker_files)

    def test_collects_languages_lockfiles_and_size(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            python_file = root / "app.py"
            typescript_file = root / "frontend.ts"
            lockfile = root / "package-lock.json"

            python_file.write_text("print('hello')\n")
            typescript_file.write_text("export const answer = 42;\n")
            lockfile.write_text("{}\n")

            profile = profile_repository(root)

            expected_size = sum(
                path.stat().st_size
                for path in (python_file, typescript_file, lockfile)
            )

            self.assertEqual(
                profile.languages,
                ("python", "typescript"),
            )
            self.assertEqual(
                profile.lockfiles,
                ("package-lock.json",),
            )
            self.assertEqual(
                profile.repository_size_bytes,
                expected_size,
            )

    def test_non_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            file_path = Path(directory) / "file.txt"
            file_path.write_text("not a repository")

            with self.assertRaises(NotADirectoryError):
                profile_repository(file_path)


if __name__ == "__main__":
    unittest.main()
