from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable
from uuid import NAMESPACE_URL, UUID, uuid5

from odessus.models import AgentCliProfile, AgentProfileReadiness


AGENT_LAUNCH_ARGV_TEMPLATES = {
    "pi": ("--print", "{prompt}"),
    "opencode": ("run", "{prompt}"),
    "codex": ("exec", "{prompt}"),
    "claude": ("--print", "{prompt}"),
    "agy": ("--print", "{prompt}"),
    "gemini": ("--prompt", "{prompt}"),
}
KNOWN_AGENT_EXECUTABLES = tuple(AGENT_LAUNCH_ARGV_TEMPLATES)
# Machine-readable, incrementally flushed output (JSON lines), checked against
# each CLI's --help. Used only when a client asks for a streamed launch and the
# profile still uses its default template; custom templates are never rewritten.
AGENT_STREAM_ARGV_TEMPLATES = {
    "pi": ("--mode", "json", "--print", "{prompt}"),
    "opencode": ("run", "--format", "json", "{prompt}"),
    "codex": ("exec", "--json", "{prompt}"),
    "claude": (
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "{prompt}",
    ),
    "agy": ("--output-format", "stream-json", "--print", "{prompt}"),
    "gemini": ("--output-format", "stream-json", "--prompt", "{prompt}"),
}
# Interactive (terminal UI) launches. An initial prompt is passed only where the
# CLI's --help documents it starts the interactive UI with that prompt.
AGENT_INTERACTIVE_PROMPT_ARGV = {
    "claude": ("{prompt}",),
    "codex": ("{prompt}",),
    "pi": ("{prompt}",),
    "agy": ("--prompt-interactive", "{prompt}"),
    "gemini": ("--prompt-interactive", "{prompt}"),
}
DEFAULT_VERSION_ARGV = ("--version",)
DEFAULT_LAUNCH_ARGV_TEMPLATE = ("{prompt}",)


def launch_argv_template_for_name(name: str) -> tuple[str, ...]:
    return AGENT_LAUNCH_ARGV_TEMPLATES.get(
        name.lower(), DEFAULT_LAUNCH_ARGV_TEMPLATE
    )


def profile_id_for_executable(executable: Path) -> UUID:
    resolved = executable.expanduser().resolve()
    return uuid5(NAMESPACE_URL, f"odessus/profile/{resolved}")


@dataclass(frozen=True, slots=True)
class DiscoveredExecutable:
    name: str
    executable: Path


class ProfileService:
    """Bounded local CLI discovery, probing, and explicit connection."""

    def __init__(
        self,
        *,
        which: Callable[[str], str | None] = shutil.which,
        runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ) -> None:
        self._which = which
        self._runner = runner

    def discover(self, custom_executable: Path | None = None) -> tuple[DiscoveredExecutable, ...]:
        candidates: list[tuple[str, Path]] = []
        for name in KNOWN_AGENT_EXECUTABLES:
            found = self._which(name)
            if found:
                candidates.append((name, Path(found).expanduser().absolute()))
        if custom_executable is not None:
            path = self._validate_executable(custom_executable)
            candidates.append((path.name, path))

        discovered: list[DiscoveredExecutable] = []
        seen: set[Path] = set()
        for name, executable in candidates:
            if executable in seen:
                continue
            seen.add(executable)
            discovered.append(DiscoveredExecutable(name, executable))
        return tuple(discovered)

    @staticmethod
    def draft(
        discovered: DiscoveredExecutable,
    ) -> AgentCliProfile:
        executable = discovered.executable.expanduser().resolve()
        return AgentCliProfile(
            id=profile_id_for_executable(executable),
            display_name=discovered.name,
            executable=executable,
            version_argv=DEFAULT_VERSION_ARGV,
            launch_argv_template=launch_argv_template_for_name(discovered.name),
            readiness=AgentProfileReadiness.DETECTED,
        )

    @staticmethod
    def upgrade_default_launch_template(
        profile: AgentCliProfile,
    ) -> AgentCliProfile:
        template = launch_argv_template_for_name(profile.display_name)
        if (
            profile.launch_argv_template == DEFAULT_LAUNCH_ARGV_TEMPLATE
            and template != DEFAULT_LAUNCH_ARGV_TEMPLATE
        ):
            return replace(profile, launch_argv_template=template)
        return profile

    def custom(
        self,
        executable: Path,
        *,
        launch_args: tuple[str, ...],
    ) -> AgentCliProfile:
        """Create a profile only for an explicitly selected runnable file."""
        resolved = self._validate_executable(executable)
        if not launch_args:
            raise ValueError("launch_args must not be empty")
        if not all(isinstance(argument, str) and argument for argument in launch_args):
            raise ValueError("launch_args must contain non-empty strings")
        if not any("{prompt}" in argument for argument in launch_args):
            raise ValueError("launch_args must contain the {prompt} placeholder")
        profile = replace(
            self.draft(DiscoveredExecutable(resolved.name, resolved)),
            launch_argv_template=tuple(launch_args),
        )
        profile.validate()
        return profile

    def probe(self, profile: AgentCliProfile) -> AgentCliProfile:
        profile.validate()
        try:
            executable = self._validate_executable(profile.executable)
            result = self._runner(
                [str(executable), *profile.version_argv],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
        except (OSError, ValueError, subprocess.SubprocessError):
            return replace(profile, readiness=AgentProfileReadiness.UNAVAILABLE)

        readiness = (
            AgentProfileReadiness.EXECUTABLE_READY
            if result.returncode == 0
            else AgentProfileReadiness.UNAVAILABLE
        )
        return replace(profile, executable=executable, readiness=readiness)

    def connect(
        self,
        profile: AgentCliProfile,
        *,
        operator_confirmation: bool,
    ) -> AgentCliProfile:
        if not operator_confirmation:
            raise ValueError("operator confirmation is required")
        if profile.readiness != AgentProfileReadiness.EXECUTABLE_READY:
            raise ValueError("profile must pass its executable probe")
        return replace(profile, readiness=AgentProfileReadiness.CONNECTED)

    @staticmethod
    def render_launch_argv(
        profile: AgentCliProfile,
        *,
        prompt: str,
        workspace: Path,
        stream: bool = False,
    ) -> tuple[str, ...]:
        profile.validate()
        if profile.readiness != AgentProfileReadiness.CONNECTED:
            raise ValueError("profile must be connected")
        if not prompt.strip():
            raise ValueError("prompt must not be blank")
        if not workspace.is_absolute():
            raise ValueError("workspace must be absolute")
        template = profile.launch_argv_template
        name = profile.display_name.lower()
        if (
            stream
            and name in AGENT_STREAM_ARGV_TEMPLATES
            and template == AGENT_LAUNCH_ARGV_TEMPLATES.get(name)
        ):
            template = AGENT_STREAM_ARGV_TEMPLATES[name]
        return (
            str(profile.executable),
            *(
                argument.replace("{prompt}", prompt).replace(
                    "{workspace}", str(workspace)
                )
                for argument in template
            ),
        )

    @staticmethod
    def render_interactive_argv(
        profile: AgentCliProfile,
        *,
        prompt: str,
    ) -> tuple[str, ...]:
        """The agent's own terminal UI, optionally seeded with a prompt."""
        profile.validate()
        if profile.readiness != AgentProfileReadiness.CONNECTED:
            raise ValueError("profile must be connected")
        template = AGENT_INTERACTIVE_PROMPT_ARGV.get(profile.display_name.lower())
        if not prompt.strip() or template is None:
            return (str(profile.executable),)
        return (str(profile.executable), *(argument.replace("{prompt}", prompt) for argument in template))

    @staticmethod
    def _validate_executable(path: Path) -> Path:
        resolved = path.expanduser().resolve(strict=True)
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            raise ValueError("agent executable must be a runnable file")
        return resolved
