import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from odessus.secrets import SecretsError, default_secrets_path, load_secrets


def write_store(directory: Path, body: str, mode: int = 0o600) -> Path:
    path = Path(directory) / "secrets.env"
    path.write_text(body, encoding="utf-8")
    path.chmod(mode)
    return path


class LoadSecretsTests(unittest.TestCase):
    def test_parses_pairs_and_skips_comments_and_blanks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_store(
                Path(directory),
                "# provider keys\nANTHROPIC_API_KEY=sk-ant-1\n\nOPENAI_API_KEY=sk-o1\n",
            )

            secrets = load_secrets(path)

        self.assertEqual(
            secrets,
            {"ANTHROPIC_API_KEY": "sk-ant-1", "OPENAI_API_KEY": "sk-o1"},
        )

    def test_value_may_contain_equals_signs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_store(Path(directory), "TOKEN=a=b=c\n")

            secrets = load_secrets(path)

        self.assertEqual(secrets["TOKEN"], "a=b=c")

    def test_duplicate_key_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_store(Path(directory), "A=1\nA=2\n")

            with self.assertRaises(SecretsError) as ctx:
                load_secrets(path)

        self.assertIn("duplicate", str(ctx.exception).lower())

    def test_missing_file_is_an_error(self):
        with self.assertRaises(SecretsError):
            load_secrets(Path("/nonexistent/secrets.env"))

    def test_world_readable_store_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_store(Path(directory), "A=1\n", mode=0o644)

            with self.assertRaises(SecretsError) as ctx:
                load_secrets(path)

        self.assertIn("chmod 600", str(ctx.exception))

    def test_override_via_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            path = write_store(Path(directory), "B=2\n")
            with mock.patch.dict(
                os.environ, {"ODESSUS_SECRETS_FILE": str(path)}
            ):
                self.assertEqual(default_secrets_path(), path)
                self.assertEqual(load_secrets(), {"B": "2"})


if __name__ == "__main__":
    unittest.main()
