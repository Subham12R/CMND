import struct
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "build-apple-assets.sh"
NORMALIZE = ROOT / "scripts" / "normalize-apple-kernel.py"


class AppleAssetScriptTests(unittest.TestCase):
    def test_normalize_unwraps_arm64_efi_image(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / "vmlinuz"
            destination = Path(directory) / "Image"
            image = bytearray(0x11000)
            image[0:2] = b"MZ"
            struct.pack_into("<I", image, 4, 0x14000001)
            struct.pack_into("<Q", image, 16, 0x20000)
            struct.pack_into("<Q", image, 24, 0xA)
            struct.pack_into("<I", image, 56, 0x644D5241)
            struct.pack_into("<I", image, 0x3C, 0x40)
            image[0x40:0x44] = b"PE\0\0"
            struct.pack_into("<HHIIIHH", image, 0x44, 0xAA64, 1, 0, 0, 0, 0xA0, 0)
            optional = 0x58
            struct.pack_into("<H", image, optional, 0x20B)
            struct.pack_into("<I", image, optional + 56, 0x20000)
            section = optional + 0xA0
            image[section : section + 8] = b".text\0\0\0"
            struct.pack_into("<IIII", image, section + 8, 0x1000, 0x10000, 0x1000, 0x10000)
            image[0x10000:0x11000] = b"kernel-code" + b"\0" * (0x1000 - 11)
            source.write_bytes(image)

            result = subprocess.run(
                [sys.executable, str(NORMALIZE), str(source), str(destination)],
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            normalized = destination.read_bytes()
            self.assertEqual(len(normalized), 0x20000)
            self.assertEqual(normalized[:2], b"\x1f\x20")
            self.assertEqual(struct.unpack_from("<I", normalized, 4)[0], 0x14000001)
            self.assertEqual(struct.unpack_from("<I", normalized, 56)[0], 0x644D5241)
            self.assertEqual(normalized[0x10000:0x1000B], b"kernel-code")

    def test_plan_is_orbstack_only_and_does_not_create_assets(self):
        with TemporaryDirectory() as directory:
            output_dir = Path(directory) / "apple-assets"
            result = subprocess.run(
                [
                    "bash",
                    str(SCRIPT),
                    "--plan",
                    "--output-dir",
                    str(output_dir),
                    "--builder",
                    "odessus-test-builder",
                    "--ubuntu-release",
                    "noble",
                    "--rootfs-size",
                    "4G",
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("runtime=orbstack", result.stdout)
        self.assertIn(f"output_dir={output_dir}", result.stdout)
        self.assertIn("ubuntu_release=noble", result.stdout)
        self.assertFalse(output_dir.exists())


if __name__ == "__main__":
    unittest.main()
