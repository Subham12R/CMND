from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from typing import Callable, Sequence

from odessus.container_runtime import resolve_container_runtime


_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class DockerImageError(ValueError):
    """The requested image is invalid or not materialized locally."""


@dataclass(frozen=True, slots=True)
class DockerImage:
    """An immutable, locally materialized Docker image reference."""

    repository: str
    digest: str

    def __post_init__(self) -> None:
        repository = self.repository.strip()
        if not repository or any(character.isspace() for character in repository):
            raise DockerImageError("Docker image repository must be non-empty")
        if "@" in repository or _has_tag(repository):
            raise DockerImageError(
                "Docker image repository must not contain a tag or digest"
            )
        if not _DIGEST_RE.fullmatch(self.digest):
            raise DockerImageError("Docker image digest must be sha256:<64 hex>")
        object.__setattr__(self, "repository", repository)

    @property
    def reference(self) -> str:
        return f"{self.repository}@{self.digest}"


def parse_docker_image(reference: str) -> DockerImage:
    """Parse the pinned form accepted by a Docker session."""
    if not isinstance(reference, str) or "@" not in reference:
        raise DockerImageError(
            "Docker sessions require a digest-pinned image reference"
        )
    repository, digest = reference.rsplit("@", 1)
    repository = _repository_without_tag(repository)
    return DockerImage(repository=repository, digest=digest)


def _has_tag(repository: str) -> bool:
    final_component = repository.rsplit("/", 1)[-1]
    return ":" in final_component


def _repository_without_tag(repository: str) -> str:
    repository = repository.strip()
    if _has_tag(repository):
        return repository.rsplit(":", 1)[0]
    return repository


def _repository_key(repository: str) -> str:
    repository = _repository_without_tag(repository).lower()
    if repository.startswith("docker.io/"):
        repository = repository[len("docker.io/") :]
    if "/" not in repository:
        repository = f"library/{repository}"
    return repository


ImageRunner = Callable[..., subprocess.CompletedProcess[str]]


def _default_runner(argv: Sequence[str], timeout: float):
    return subprocess.run(
        list(argv),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def resolve_docker_image(
    reference: str,
    *,
    runner: ImageRunner | None = None,
    docker_prefix: tuple[str, ...] = ("docker",),
    timeout_seconds: float = 10.0,
) -> DockerImage:
    """Resolve a locally present tag to a digest without pulling it."""
    if not isinstance(reference, str) or not reference.strip():
        raise DockerImageError("Docker image reference must be non-empty")

    requested_digest: str | None = None
    requested_repository = reference.strip()
    if "@" in requested_repository:
        parsed = parse_docker_image(requested_repository)
        requested_repository = parsed.repository
        requested_digest = parsed.digest
    else:
        requested_repository = _repository_without_tag(requested_repository)
        if not requested_repository:
            raise DockerImageError("Docker image repository must be non-empty")

    run = runner or _default_runner
    inspect_reference = reference.strip()
    argv = [
        *docker_prefix,
        "image",
        "inspect",
        "--format",
        "{{json .RepoDigests}}",
        inspect_reference,
    ]
    try:
        result = run(argv, timeout_seconds)
    except (OSError, subprocess.SubprocessError) as error:
        raise DockerImageError(
            f"could not inspect local Docker image: {type(error).__name__}"
        ) from error

    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()
        suffix = f": {detail[0][:200]}" if detail else ""
        raise DockerImageError(
            f"Docker image {inspect_reference!r} is not present locally{suffix}"
        )

    try:
        repo_digests = json.loads(result.stdout or "null")
    except (TypeError, json.JSONDecodeError) as error:
        raise DockerImageError(
            "Docker image inspect returned invalid RepoDigests"
        ) from error
    if not isinstance(repo_digests, list):
        raise DockerImageError("Docker image inspect returned no RepoDigests")

    candidates: list[DockerImage] = []
    for value in repo_digests:
        if not isinstance(value, str) or "@" not in value:
            continue
        try:
            candidate = parse_docker_image(value)
        except DockerImageError:
            continue
        if _repository_key(candidate.repository) == _repository_key(
            requested_repository
        ):
            candidates.append(candidate)

    if requested_digest is not None:
        candidates = [
            candidate
            for candidate in candidates
            if candidate.digest == requested_digest
        ]
        if not candidates:
            raise DockerImageError(
                f"local Docker image digest does not match {requested_digest}"
            )
    elif not candidates:
        raise DockerImageError(
            f"Docker image {inspect_reference!r} has no local immutable digest"
        )

    return DockerImage(
        repository=requested_repository,
        digest=candidates[0].digest,
    )


class DockerImageRegistry:
    """Small process-local registry of operator-materialized images."""

    def __init__(
        self,
        *,
        runner: ImageRunner | None = None,
        docker_prefix: tuple[str, ...] | None = ("docker",),
        timeout_seconds: float = 10.0,
    ) -> None:
        self._runner = runner
        self._docker_prefix = docker_prefix
        self._timeout_seconds = timeout_seconds
        self._images: dict[str, DockerImage] = {}

    def register(self, reference: str) -> DockerImage:
        prefix = self._docker_prefix
        if prefix is None:
            runtime = resolve_container_runtime(runner=self._runner or _default_runner)
            if not runtime.available:
                raise DockerImageError(
                    "; ".join(runtime.issues)
                    or "no local Docker-compatible daemon"
                )
            prefix = runtime.docker_prefix or ("docker",)
        image = resolve_docker_image(
            reference,
            runner=self._runner,
            docker_prefix=prefix,
            timeout_seconds=self._timeout_seconds,
        )
        self._images[image.reference] = image
        return image

    def get(self, reference: str) -> DockerImage:
        image = parse_docker_image(reference)
        try:
            return self._images[image.reference]
        except KeyError as error:
            raise DockerImageError(
                f"Docker image {image.reference!r} is not registered"
            ) from error

    def is_registered(self, image: DockerImage | str) -> bool:
        try:
            reference = (
                image.reference
                if isinstance(image, DockerImage)
                else parse_docker_image(image).reference
            )
        except DockerImageError:
            return False
        return reference in self._images


register_docker_image = resolve_docker_image
