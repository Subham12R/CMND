import tempfile
import unittest
from pathlib import Path

from odessus import apple_virtualization
from odessus.apple_virtualization import apple_virtualization_doctor


class AppleVirtualizationDoctorTests(unittest.TestCase):
    def test_reports_capable_on_apple_silicon_with_framework(self):
        report = apple_virtualization_doctor(
            system="Darwin",
            machine="arm64",
            framework_exists=lambda path: True,
        )

        self.assertTrue(report.host_capable)
        self.assertFalse(report.executor_available)
        self.assertIn("executor is not installed", report.issues[0])

    def test_reports_unsupported_off_macos_without_claiming_vm_isolation(self):
        report = apple_virtualization_doctor(
            system="Linux",
            machine="arm64",
            framework_exists=lambda path: True,
        )

        self.assertFalse(report.host_capable)
        self.assertFalse(report.executor_available)
        self.assertIn("macOS", report.issues[0])

    def test_rejects_executor_without_virtualization_entitlement(self):
        with tempfile.TemporaryDirectory() as directory:
            executor = Path(directory) / "executor"
            executor.write_text("fixture", encoding="utf-8")
            executor.chmod(0o755)

            report = apple_virtualization_doctor(
                system="Darwin",
                machine="arm64",
                framework_exists=lambda path: True,
                executor=executor,
                entitlement_exists=lambda path: False,
            )

        self.assertTrue(report.host_capable)
        self.assertFalse(report.executor_available)
        self.assertIn("entitlement", " ".join(report.issues))

    def test_loads_complete_asset_configuration_without_checking_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            load = getattr(apple_virtualization, "load_apple_virtualization_config", None)
            self.assertIsNotNone(load)
            config, issues = load(
                {
                    "ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR": str(root / "helper"),
                    "ODESSUS_APPLE_VIRTUALIZATION_KERNEL": str(root / "Image"),
                    "ODESSUS_APPLE_VIRTUALIZATION_ROOTFS": str(root / "rootfs.ext4"),
                }
            )

        self.assertIsNotNone(config)
        self.assertEqual(issues, ())
        self.assertEqual(config.vcpu_count, 2)
        self.assertEqual(config.memory_mib, 512)
        self.assertEqual(config.vsock_port, 1024)

    def test_rejects_incomplete_or_relative_asset_configuration(self):
        load = getattr(apple_virtualization, "load_apple_virtualization_config", None)
        self.assertIsNotNone(load)

        config, issues = load(
            {
                "ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR": "helper",
                "ODESSUS_APPLE_VIRTUALIZATION_KERNEL": "/tmp/Image",
            }
        )

        self.assertIsNone(config)
        self.assertTrue(any("absolute" in issue for issue in issues))
        self.assertTrue(any("rootfs" in issue for issue in issues))

    def test_rejects_invalid_vm_resource_configuration(self):
        load = getattr(apple_virtualization, "load_apple_virtualization_config", None)
        self.assertIsNotNone(load)
        base = {
            "ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR": "/tmp/helper",
            "ODESSUS_APPLE_VIRTUALIZATION_KERNEL": "/tmp/Image",
            "ODESSUS_APPLE_VIRTUALIZATION_ROOTFS": "/tmp/rootfs.ext4",
        }

        for variable, value, expected in (
            ("ODESSUS_APPLE_VIRTUALIZATION_VCPUS", "0", "positive"),
            ("ODESSUS_APPLE_VIRTUALIZATION_MEMORY_MIB", "-1", "positive"),
            (
                "ODESSUS_APPLE_VIRTUALIZATION_VSOCK_PORT",
                "70000",
                "between 1 and 65535",
            ),
        ):
            config, issues = load({**base, variable: value})
            self.assertIsNone(config)
            self.assertIn(expected, " ".join(issues))

    def test_reports_unreadable_asset_separately_from_missing_asset(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executor = root / "odessus-apple-vm"
            kernel = root / "Image"
            rootfs = root / "rootfs.ext4"
            for path in (executor, kernel, rootfs):
                path.write_text("fixture", encoding="utf-8")
            executor.chmod(0o755)

            report = apple_virtualization_doctor(
                system="Darwin",
                machine="arm64",
                framework_exists=lambda path: True,
                executor=executor,
                kernel=kernel,
                rootfs=rootfs,
                entitlement_exists=lambda path: True,
                asset_readable=lambda path: path != kernel,
            )

        self.assertTrue(report.host_capable)
        self.assertFalse(report.executor_available)
        self.assertIn("kernel is not readable", " ".join(report.issues))

    def test_reports_ready_when_entitled_helper_and_assets_are_available(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            executor = root / "odessus-apple-vm"
            kernel = root / "Image"
            rootfs = root / "rootfs.ext4"
            executor.write_text("helper", encoding="utf-8")
            executor.chmod(0o755)
            kernel.write_text("kernel", encoding="utf-8")
            rootfs.write_text("rootfs", encoding="utf-8")

            report = apple_virtualization_doctor(
                system="Darwin",
                machine="arm64",
                framework_exists=lambda path: True,
                executor=executor,
                kernel=kernel,
                rootfs=rootfs,
                entitlement_exists=lambda path: True,
            )

        self.assertTrue(report.host_capable)
        self.assertTrue(report.executor_available)
        self.assertEqual(report.issues, ())


if __name__ == "__main__":
    unittest.main()
