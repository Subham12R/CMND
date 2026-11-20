"""Isolated (Docker) agent sessions launched from the control plane.

An agent runs headless inside the proven Docker allowlisted-egress path: a
hardened container whose only network route is the egress proxy, allowing just
the agent's provider endpoint, with its credential injected from the local
secret store. The control plane supervises the exact `odessus run` command the
proof uses, so policy, enforcement and evidence are identical.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from odessus.container_runtime import resolve_container_runtime
from odessus.doctor import DEFAULT_PROXY_BINARY
from odessus.images import DockerImageError, resolve_docker_image
from odessus.secrets import SecretsError, default_secrets_path, load_secrets


@dataclass(frozen=True, slots=True)
class AgentContainer:
    name: str
    image: str
    allow_hosts: tuple[str, ...]
    secret: str
    argv: tuple[str, ...]
    build_hint: str


AGENT_CONTAINERS: dict[str, AgentContainer] = {
    "claude": AgentContainer(
        name="claude",
        image=os.environ.get("ODESSUS_AGENT_IMAGE_CLAUDE", "odessus-claude-agent:proof"),
        allow_hosts=("api.anthropic.com:443",),
        secret="CLAUDE_CODE_OAUTH_TOKEN",
        argv=("claude", "--print", "--output-format", "stream-json", "--verbose", "{prompt}"),
        build_hint="docker build -t odessus-claude-agent:proof docker/claude-agent",
    ),
}

TASK_JSON = '{"filesystem": "scoped_write", "network": "allowlisted", "agent_cli": true, "native_processes": true}\n'


@dataclass(frozen=True, slots=True)
class IsolationOption:
    mode: str
    available: bool
    reason: str | None = None
    fix: str | None = None
    can_start_runtime: bool = False

    def document(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "available": self.available,
            "reason": self.reason,
            "fix": self.fix,
            "can_start_runtime": self.can_start_runtime,
        }


def startable_runtime() -> str | None:
    """An installed but stopped runtime the operator can start from the app."""
    if Path("/Applications/OrbStack.app").exists():
        return "OrbStack"
    if Path("/Applications/Docker.app").exists():
        return "Docker"
    return None


def docker_option(agent_name: str, *, secrets_path: Path | None = None) -> IsolationOption:
    """Whether this agent can run in Docker right now, and if not, exactly why."""
    spec = AGENT_CONTAINERS.get(agent_name.lower())
    if spec is None:
        return IsolationOption("docker", False, f"No container image for {agent_name} yet",
                               "Isolated runs are available for claude today")
    runtime = resolve_container_runtime()
    if not runtime.available:
        app = startable_runtime()
        return IsolationOption("docker", False, "Docker isn't running",
                               f"Start {app}" if app else "Install OrbStack or Docker Desktop",
                               can_start_runtime=app is not None)
    try:
        resolve_docker_image(spec.image, docker_prefix=runtime.docker_prefix)
    except DockerImageError:
        return IsolationOption("docker", False, f"Image {spec.image} is not built", spec.build_hint)
    if not DEFAULT_PROXY_BINARY.is_file():
        return IsolationOption("docker", False, "Egress proxy is not built",
                               "scripts/build-docker-egress-proxy.sh")
    try:
        names = load_secrets(secrets_path or default_secrets_path())
    except SecretsError as error:
        return IsolationOption("docker", False, str(error), f"add {spec.secret}=… to ~/.odessus/secrets.env")
    if spec.secret not in names:
        return IsolationOption("docker", False, f"{spec.secret} is not in the secret store",
                               f"add {spec.secret}=… to ~/.odessus/secrets.env")
    return IsolationOption("docker", True)


def start_runtime() -> str | None:
    """Open the installed runtime app; the doctor confirms when it is up."""
    app = startable_runtime()
    if app is None:
        return None
    subprocess.run(["open", "-a", app], check=False, timeout=10)
    return app


def isolated_argv(
    *,
    python: str,
    spec: AgentContainer,
    repository: Path,
    prompt: str,
    task_file: Path,
    sessions_root: Path,
    session_hex: str,
    image_reference: str,
) -> list[str]:
    argv = [
        python, "-m", "odessus", "run",
        "--repository", str(repository),
        "--task", str(task_file),
        "--exec",
        "--image", image_reference,
        "--egress-proxy-binary", str(DEFAULT_PROXY_BINARY),
        "--sessions-root", str(sessions_root),
        "--session-id", session_hex,
        "--secret", spec.secret,
        "--json",
    ]
    for host in spec.allow_hosts:
        argv += ["--allow-host", host]
    argv += ["--", *(part.replace("{prompt}", prompt) for part in spec.argv)]
    return argv
