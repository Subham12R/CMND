import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from uuid import UUID

from odessus.models import AgentCliProfile, AgentProfileReadiness
from odessus.profiles import (
    DEFAULT_VERSION_ARGV,
    DiscoveredExecutable,
    ProfileService,
)


class ProfileServiceTests(unittest.TestCase):
    def test_draft_has_stable_identity_and_headless_launch_contract(self):
        discovered = DiscoveredExecutable("codex", Path("/opt/bin/codex"))

        first = ProfileService.draft(discovered)
        second = ProfileService.draft(discovered)

        self.assertEqual(first.id, second.id)
        self.assertEqual(first.version_argv, DEFAULT_VERSION_ARGV)
        self.assertEqual(first.launch_argv_template, ("exec", "{prompt}"))
        self.assertEqual(first.readiness, AgentProfileReadiness.DETECTED)
        self.assertTrue(first.executable.is_absolute())

    def test_known_profiles_use_non_interactive_launch_templates(self):
        expected = {
            "pi": ("--print", "{prompt}"),
            "opencode": ("run", "{prompt}"),
            "codex": ("exec", "{prompt}"),
            "claude": ("--print", "{prompt}"),
            "agy": ("--print", "{prompt}"),
            "gemini": ("--prompt", "{prompt}"),
        }

        for name, template in expected.items():
            profile = ProfileService.draft(
                DiscoveredExecutable(name, Path(f"/opt/bin/{name}"))
            )
            self.assertEqual(profile.launch_argv_template, template)

    def test_discovery_checks_only_known_names_and_deduplicates_paths(self):
        calls = []

        def which(name):
            calls.append(name)
            return "/opt/tools/agent" if name in {"pi", "codex"} else None

        service = ProfileService(which=which)

        discovered = service.discover()

        self.assertEqual(
            calls,
            ["pi", "opencode", "codex", "claude", "agy", "gemini"],
        )
        self.assertEqual(len(discovered), 1)
        self.assertEqual(discovered[0].executable, Path("/opt/tools/agent"))

    def test_custom_profile_requires_absolute_runnable_path_and_explicit_template(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "custom-agent"
            executable.write_text("#!/bin/sh\n", encoding="utf-8")
            executable.chmod(0o700)

            profile = ProfileService().custom(
                executable,
                launch_args=("--print", "{prompt}"),
            )

        self.assertEqual(profile.display_name, "custom-agent")
        self.assertEqual(profile.launch_argv_template, ("--print", "{prompt}"))
        self.assertEqual(profile.readiness, AgentProfileReadiness.DETECTED)

    def test_custom_profile_rejects_templates_without_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "custom-agent"
            executable.write_text("#!/bin/sh\n", encoding="utf-8")
            executable.chmod(0o700)

            with self.assertRaisesRegex(ValueError, "prompt"):
                ProfileService().custom(executable, launch_args=("--yes",))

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

    def test_stream_and_interactive_argv_place_agy_flags_before_prompt(self):
        agy = AgentCliProfile(
            id=UUID("25c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            display_name="agy",
            executable=Path("/opt/bin/agy"),
            version_argv=("--version",),
            launch_argv_template=("--print", "{prompt}"),
            readiness=AgentProfileReadiness.CONNECTED,
        )
        stream_argv = ProfileService.render_launch_argv(
            agy,
            prompt="audit repo",
            workspace=Path("/tmp/workspace"),
            stream=True,
        )
        self.assertEqual(
            stream_argv,
            ("/opt/bin/agy", "--output-format", "stream-json", "--print", "audit repo"),
        )
        interactive_argv = ProfileService.render_interactive_argv(
            agy,
            prompt="audit repo",
        )
        self.assertEqual(
            interactive_argv,
            ("/opt/bin/agy", "--prompt-interactive", "audit repo"),
        )


if __name__ == "__main__":
    unittest.main()
