import tempfile
import unittest
from pathlib import Path

from odessus.microvm import (
    FirecrackerConfig,
    doctor,
    doctor_host,
)


class MicrovmDoctorTests(unittest.TestCase):
    def test_linux_with_required_assets_is_available(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)

            binary = root / "firecracker"
            kernel = root / "vmlinux"
            rootfs = root / "rootfs.ext4"
            kvm = root / "kvm"

            for path in (binary, kernel, rootfs, kvm):
                path.write_text("fixture")

            report = doctor(
                FirecrackerConfig(
                    binary=binary,
                    kernel=kernel,
                    rootfs=rootfs,
                ),
                system_name="Linux",
                kvm_path=kvm,
            )

            self.assertTrue(report.available)
            self.assertEqual(report.issues, ())

    def test_macos_with_missing_assets_is_unavailable(self):
        root = Path("/missing")

        report = doctor(
            FirecrackerConfig(
                binary=root / "firecracker",
                kernel=root / "vmlinux",
                rootfs=root / "rootfs.ext4",
            ),
            system_name="Darwin",
            kvm_path=root / "kvm",
        )

        self.assertFalse(report.available)
        self.assertIn(
            "Firecracker requires a Linux host",
            report.issues,
        )
        self.assertIn("/dev/kvm is unavailable", report.issues)

class MicrovmDoctorHostTests(unittest.TestCase):
    def test_host_only_doctor_answers_without_any_assets(self):
        root = Path("/missing")

        report = doctor_host(
            system_name="Darwin",
            kvm_path=root / "kvm",
        )

        self.assertFalse(report.available)
        self.assertIn("Firecracker requires a Linux host", report.issues)

    def test_host_only_doctor_passes_on_capable_linux(self):
        with tempfile.TemporaryDirectory() as directory:
            kvm = Path(directory) / "kvm"
            kvm.write_text("fixture")

            report = doctor_host(
                system_name="Linux",
                kvm_path=kvm,
            )

            self.assertTrue(report.available)
            self.assertEqual(report.issues, ())


if __name__ == "__main__":
    unittest.main()
