from __future__ import annotations

import os
from pathlib import Path
import json

from odessus.models import RepositoryProfile


IGNORED_DIRECTORIES = {
    ".git",
    ".venv",
    "__pycache__",
    "node_modules",
    "venv",
}

LANGUAGE_BY_SUFFIX = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
    ".cpp": "cpp",
    ".c": "c",
}

LOCKFILE_NAMES = {
    "package-lock.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "poetry.lock",
    "Cargo.lock",
    "go.sum",
}

PACKAGE_MANAGER_BY_LOCKFILE = {
    "pnpm-lock.yaml": "pnpm",
    "package-lock.json": "npm",
    "yarn.lock": "yarn",
    "poetry.lock": "poetry",
    "Cargo.lock": "cargo",
    "go.sum": "go",
}

NATIVE_DEPENDENCY_MARKERS = {
    "better-sqlite3",
    "bcrypt",
    "canvas",
    "ffi-napi",
    "node-gyp",
    "sharp",
}


def package_manifest_signals(
    path: Path,
) -> tuple[str | None, bool]:
    if path.stat().st_size > 1_048_576:
        return None, False

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None, False

    if not isinstance(data, dict):
        return None, False

    scripts = data.get("scripts", {})
    if not isinstance(scripts, dict):
        scripts = {}

    test_runner = None

    for candidate in ("vitest", "jest", "mocha", "pytest"):
        if any(candidate in str(command) for command in scripts.values()):
            test_runner = candidate
            break

    dependencies: set[str] = set()
    for field in ("dependencies", "devDependencies"):
        values = data.get(field, {})
        if isinstance(values, dict):
            dependencies.update(values)

    native_dependencies = bool(
        dependencies.intersection(NATIVE_DEPENDENCY_MARKERS)
    )

    return test_runner, native_dependencies


def profile_repository(root: Path) -> RepositoryProfile:
    root = root.expanduser().resolve()

    if not root.is_dir():
        raise NotADirectoryError(root)

    package_manager = None
    test_runner = None
    native_dependencies = False
    docker_files = False
    has_package_json = False
    languages: set[str] = set()
    lockfiles: list[str] = []
    repository_size_bytes = 0

    for current, directories, filenames in os.walk(
        root,
        followlinks=False,
    ):
        current_path = Path(current)

        directories[:] = sorted(
            directory
            for directory in directories
            if directory not in IGNORED_DIRECTORIES
            and not (current_path / directory).is_symlink()
        )

        for filename in sorted(filenames):
            path = current_path / filename

            if path.is_symlink():
                continue

            if filename == "package.json":
                has_package_json = True
                test_runner, native_dependencies = package_manifest_signals(path)

            if filename in {"Dockerfile", "docker-compose.yml", "compose.yaml"}:
                docker_files = True

            repository_size_bytes += path.stat().st_size

            language = LANGUAGE_BY_SUFFIX.get(path.suffix.lower())
            if language is not None:
                languages.add(language)

            if filename in LOCKFILE_NAMES:
                lockfiles.append(str(path.relative_to(root)))

    for lockfile, manager in PACKAGE_MANAGER_BY_LOCKFILE.items():
        if any(Path(lockfile_path).name == lockfile for lockfile_path in lockfiles):
            package_manager = manager
            break

    if package_manager is None and has_package_json:
        package_manager = "npm"

    return RepositoryProfile(
        languages=tuple(sorted(languages)),
        package_manager=package_manager,
        test_runner=test_runner,
        native_dependencies=native_dependencies,
        docker_files=docker_files,
        lockfiles=tuple(sorted(lockfiles)),
        repository_size_bytes=repository_size_bytes,
    )
