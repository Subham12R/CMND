import tempfile
import unittest
from pathlib import Path

from odessus.host_capabilities import (
    HostBackendReport,
    WindowsCapabilityChecks,
    host_backend,
)
from odessus.models import IsolationMode
from odessus.microvm import FirecrackerConfig


class HostBackendTests(unittest.TestCase):
    def test_linux_kvm_with_firecracker_assets_is_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            binary = root / "firecracker"
            kernel = root / "vmlinux"
            rootfs = root / "rootfs.ext4"
            kvm = root / "kvm"
            for path in (binary, kernel, rootfs, kvm):
                path.write_text("fixture", encoding="utf-8")

            report = host_backend(
                system="Linux",
                machine="x86_64",
                kvm_path=kvm,
                firecracker_config=FirecrackerConfig(binary, kernel, rootfs),
            )

        self.assertIsInstance(report, HostBackendReport)
        self.assertEqual(report.mode, IsolationMode.FIRECRACKER)
        self.assertTrue(report.ready)
        self.assertEqual(report.issues, ())

    def test_linux_without_kvm_names_the_missing_host_capability(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = FirecrackerConfig(
                root / "firecracker",
                root / "vmlinux",
                root / "rootfs.ext4",
            )
            report = host_backend(
                system="Linux",
                machine="x86_64",
                kvm_path=root / "kvm",
                firecracker_config=config,
            )

        self.assertEqual(report.mode, IsolationMode.FIRECRACKER)
        self.assertFalse(report.ready)
        self.assertIn("/dev/kvm is unavailable", report.issues)

    def test_darwin_uses_apple_virtualization_doctor(self):
        report = host_backend(
            system="Darwin",
            machine="arm64",
            framework_exists=lambda path: True,
        )

        self.assertEqual(report.mode, IsolationMode.APPLE_VIRTUALIZATION)
        self.assertFalse(report.ready)
        self.assertIn("executor is not installed", report.issues[0])

    def test_darwin_reads_complete_apple_asset_configuration_from_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            helper = root / "odessus-apple-vm"
            kernel = root / "Image"
            rootfs = root / "rootfs.ext4"
            helper.write_text("helper", encoding="utf-8")
            helper.chmod(0o755)
            kernel.write_text("kernel", encoding="utf-8")
            rootfs.write_text("rootfs", encoding="utf-8")

            report = host_backend(
                system="Darwin",
                machine="arm64",
                env={
                    "ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR": str(helper),
                    "ODESSUS_APPLE_VIRTUALIZATION_KERNEL": str(kernel),
                    "ODESSUS_APPLE_VIRTUALIZATION_ROOTFS": str(rootfs),
                },
                framework_exists=lambda path: True,
                entitlement_exists=lambda path: True,
            )

        self.assertEqual(report.mode, IsolationMode.APPLE_VIRTUALIZATION)
        self.assertTrue(report.ready)
        self.assertEqual(report.issues, ())

    def test_windows_pro_checks_can_select_hyperv_without_network_probes(self):
        report = host_backend(
            system="Windows",
            machine="AMD64",
            windows_checks=WindowsCapabilityChecks(
                edition="Pro",
                hyperv_enabled=True,
                slat_supported=True,
                virtualization_firmware_enabled=True,
            ),
        )

        self.assertEqual(report.mode, IsolationMode.HYPERV)
        self.assertTrue(report.ready)
        self.assertEqual(report.issues, ())

    def test_windows_without_real_probes_reports_hyperv_candidate_and_reason(self):
        report = host_backend(system="Windows", machine="AMD64")

        self.assertEqual(report.mode, IsolationMode.HYPERV)
        self.assertFalse(report.ready)
        self.assertTrue(report.issues)

    def test_wsl2_is_only_ready_when_nested_kvm_is_verified(self):
        report = host_backend(
            system="Windows",
            machine="AMD64",
            windows_checks=WindowsCapabilityChecks(
                edition="Home",
                hyperv_enabled=False,
                slat_supported=False,
                virtualization_firmware_enabled=False,
                wsl2_available=True,
                nested_virtualization=True,
                wsl2_kvm_available=True,
            ),
        )

        self.assertEqual(report.mode, IsolationMode.WSL2)
        self.assertTrue(report.ready)

    def test_unsupported_host_is_explicitly_degraded(self):
        report = host_backend(system="FreeBSD", machine="amd64")

        self.assertIsNone(report.mode)
        self.assertIsNone(report.ready)
        self.assertTrue(report.issues)


if __name__ == "__main__":
    unittest.main()
