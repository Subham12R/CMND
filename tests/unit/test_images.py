import json
import subprocess
import unittest

from odessus.images import (
    DockerImage,
    DockerImageError,
    DockerImageRegistry,
    parse_docker_image,
)


DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64


class _Runner:
    def __init__(self, *, repo_digests, returncode=0, stderr=""):
        self.repo_digests = repo_digests
        self.returncode = returncode
        self.stderr = stderr
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append((list(argv), timeout))
        return subprocess.CompletedProcess(
            argv,
            self.returncode,
            json.dumps(self.repo_digests),
            self.stderr,
        )


class DockerImageReferenceTests(unittest.TestCase):
    def test_parses_immutable_sha256_reference(self):
        image = parse_docker_image(f"ubuntu@{DIGEST_A}")

        self.assertEqual(
            image,
            DockerImage(repository="ubuntu", digest=DIGEST_A),
        )
        self.assertEqual(image.reference, f"ubuntu@{DIGEST_A}")

    def test_rejects_tag_only_reference_for_sessions(self):
        with self.assertRaisesRegex(DockerImageError, "digest"):
            parse_docker_image("ubuntu:24.04")

    def test_rejects_non_sha256_digest(self):
        with self.assertRaisesRegex(DockerImageError, "sha256"):
            parse_docker_image("ubuntu@sha512:" + "a" * 128)


class DockerImageRegistryTests(unittest.TestCase):
    def test_register_resolves_a_local_tag_without_pulling(self):
        runner = _Runner(repo_digests=[f"ubuntu@{DIGEST_A}"])
        registry = DockerImageRegistry(
            runner=runner,
            docker_prefix=("docker",),
        )

        image = registry.register("ubuntu:24.04")

        self.assertEqual(image.reference, f"ubuntu@{DIGEST_A}")
        self.assertTrue(registry.is_registered(image))
        self.assertEqual(
            runner.calls[0][0],
            [
                "docker",
                "image",
                "inspect",
                "--format",
                "{{json .RepoDigests}}",
                "ubuntu:24.04",
            ],
        )
        self.assertFalse(any("pull" in arg for arg in runner.calls[0][0]))

    def test_register_rejects_a_digest_not_materialized_locally(self):
        runner = _Runner(repo_digests=[f"ubuntu@{DIGEST_B}"])
        registry = DockerImageRegistry(
            runner=runner,
            docker_prefix=("docker",),
        )

        with self.assertRaisesRegex(DockerImageError, "digest"):
            registry.register(f"ubuntu@{DIGEST_A}")

        self.assertFalse(registry.is_registered(f"ubuntu@{DIGEST_A}"))

    def test_registry_does_not_resolve_a_tag_as_a_session_image(self):
        runner = _Runner(repo_digests=[f"ubuntu@{DIGEST_A}"])
        registry = DockerImageRegistry(
            runner=runner,
            docker_prefix=("docker",),
        )

        with self.assertRaisesRegex(DockerImageError, "digest"):
            registry.get("ubuntu:24.04")


if __name__ == "__main__":
    unittest.main()
