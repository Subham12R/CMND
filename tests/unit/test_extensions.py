import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from uuid import UUID

from odessus.extensions import load_extension_manifest


class ExtensionManifestTests(unittest.TestCase):
    def test_loads_local_manifest_and_hashes_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "skill.md"
            source.write_text("# fixture\n", encoding="utf-8")
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "id": "15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6",
                        "name": "fixture skill",
                        "version": "1.0.0",
                        "source_path": str(source),
                        "kind": "skill",
                        "compatible_profile_kinds": ["pi", "codex"],
                    }
                ),
                encoding="utf-8",
            )

            manifest = load_extension_manifest(manifest_path)

        self.assertEqual(manifest.id, UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"))
        self.assertEqual(manifest.status, "registered")
        self.assertEqual(manifest.compatible_profile_kinds, ("pi", "codex"))
        self.assertEqual(
            manifest.content_digest,
            hashlib.sha256(b"# fixture\n").hexdigest(),
        )

    def test_rejects_relative_manifest_and_source_paths(self):
        with self.assertRaisesRegex(ValueError, "manifest path must be absolute"):
            load_extension_manifest(Path("manifest.json"))

        with tempfile.TemporaryDirectory() as directory:
            manifest_path = Path(directory) / "manifest.json"
            manifest_path.write_text(
                json.dumps(
                    {
                        "id": "15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6",
                        "name": "fixture skill",
                        "version": "1.0.0",
                        "source_path": "skill.md",
                        "kind": "skill",
                        "compatible_profile_kinds": ["pi"],
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "source_path must be absolute"):
                load_extension_manifest(manifest_path)


if __name__ == "__main__":
    unittest.main()
