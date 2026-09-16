import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from uuid import UUID

from odessus.models import AgentCliProfile, AgentProfileReadiness
from odessus.profiles import (
    DEFAULT_LAUNCH_ARGV_TEMPLATE,
    DEFAULT_VERSION_ARGV,
    DiscoveredExecutable,
    ProfileService,
)


class ProfileServiceTests(unittest.TestCase):
    def test_draft_has_stable_identity_and_tokenized_launch_contract(self):
        discovered = DiscoveredExecutable("pi", Path("/opt/bin/pi"))

        first = ProfileService.draft(discovered)
        second = ProfileService.draft(discovered)

        self.assertEqual(first.id, second.id)
        self.assertEqual(first.version_argv, DEFAULT_VERSION_ARGV)
        self.assertEqual(first.launch_argv_template, DEFAULT_LAUNCH_ARGV_TEMPLATE)
        self.assertEqual(first.readiness, AgentProfileReadiness.DETECTED)
        self.assertTrue(first.executable.is_absolute())

    def test_discovery_checks_only_known_names_and_deduplicates_paths(self):
        calls = []

        def which(name):
            calls.append(name)
            return "/opt/tools/agent" if name in {"pi", "codex"} else None

        service = ProfileService(which=which)

        discovered = service.discover()

        self.assertEqual(calls, ["pi", "opencode", "codex", "claude"])
        self.assertEqual(len(discovered), 1)
        self.assertEqual(discovered[0].executable, Path("/opt/tools/agent"))

    def test_probe_uses_argv_without_shell_and_marks_executable_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "agent"
            executable.write_text("#!/bin/sh\n", encoding="utf-8")
            executable.chmod(0o700)
            calls = []

            def run(argv, **kwargs):
                calls.append((argv, kwargs))
                return subprocess.CompletedProcess(argv, 0, "agent 1.0\n", "")

            profile = AgentCliProfile(
                id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
                display_name="Fixture",
                executable=executable,
                version_argv=("--version",),
                launch_argv_template=("--prompt", "{prompt}"),
            )

            result = ProfileService(runner=run).probe(profile)

            self.assertEqual(result.readiness, AgentProfileReadiness.EXECUTABLE_READY)
            self.assertEqual(calls[0][0], [str(executable.resolve()), "--version"])
            self.assertNotIn("shell", calls[0][1])
            self.assertEqual(calls[0][1]["timeout"], 5.0)

    def test_connect_requires_operator_confirmation_and_successful_probe(self):
        profile = AgentCliProfile(
            id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            display_name="Fixture",
            executable=Path("/opt/tools/agent"),
            version_argv=("--version",),
            launch_argv_template=("{prompt}",),
            readiness=AgentProfileReadiness.EXECUTABLE_READY,
        )
        service = ProfileService()

        with self.assertRaisesRegex(ValueError, "confirmation"):
            service.connect(profile, operator_confirmation=False)

        connected = service.connect(profile, operator_confirmation=True)
        self.assertEqual(connected.readiness, AgentProfileReadiness.CONNECTED)


if __name__ == "__main__":
    unittest.main()
