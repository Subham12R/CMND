from __future__ import annotations

import fnmatch
import hashlib
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path


class WorkspacePathError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class WorkspaceSnapshot:
    source_root: Path
    workspace_root: Path
    source_hash: str
    workspace_hash: str

    def cleanup(self) -> None:
        shutil.rmtree(self.workspace_root.parent)


# Build artifact and dependency directories excluded from workspace copies
# and source hashes so launching a session on a Node/Python/Next/Rust/Swift
# repository completes in milliseconds instead of copying gigabytes of vendor
# trees that would block the stdio adapter beyond its RPC timeout.
EXCLUDED_DIRECTORY_NAMES = frozenset(
    {
        "node_modules",
        ".next",
        ".nuxt",
        ".svelte-kit",
        ".turbo",
        ".parcel-cache",
        ".venv",
        "venv",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".build",
        "DerivedData",
    }
)


def _excluded_relative_paths(
    root: Path,
    sessions_root: Path | None = None,
) -> frozenset[Path]:
    exclusions = {Path(".odessus"), Path(".odessus") / "sessions"}
    if sessions_root is not None:
        candidate = sessions_root.expanduser().resolve()
        try:
            relative = candidate.relative_to(root)
        except ValueError:
            pass
        else:
            if relative != Path("."):
                exclusions.add(relative)
    return frozenset(exclusions)


# Files an agent's working copy must never receive. Mirrors the Merkle
# index's secret patterns; matched on file names (not directories) at any depth.
SECRET_FILE_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.keystore",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    ".netrc",
    ".npmrc",
    ".pypirc",
    "credentials.json",
    "secrets.env",
)


# Committed templates that only look secret by name.
_SECRET_NAME_EXCEPTIONS = frozenset({".env.example", ".env.sample", ".env.template", ".env.dist"})


def is_secret_file_name(name: str) -> bool:
    if name in _SECRET_NAME_EXCEPTIONS:
        return False
    return any(fnmatch.fnmatch(name, pattern) for pattern in SECRET_FILE_PATTERNS)


def _copy_ignore(root: Path, exclusions: frozenset[Path]):
    def ignore(current: str, names: list[str]) -> list[str]:
        current_path = Path(current)
        current_relative = current_path.relative_to(root)
        ignored = []
        for name in names:
            if name in EXCLUDED_DIRECTORY_NAMES:
                ignored.append(name)
            elif current_relative / name in exclusions:
                ignored.append(name)
            elif is_secret_file_name(name) and not (current_path / name).is_dir():
                ignored.append(name)
        return ignored

    return ignore


def hash_tree(
    root: Path,
    *,
    sessions_root: Path | None = None,
) -> str:
    root = root.expanduser().resolve()

    if not root.is_dir():
        raise NotADirectoryError(root)

    exclusions = _excluded_relative_paths(root, sessions_root)
    paths: list[Path] = []
    for current, directories, files in os.walk(root, topdown=True):
        current_path = Path(current)
        current_relative = current_path.relative_to(root)
        directories[:] = [
            name
            for name in directories
            if name not in EXCLUDED_DIRECTORY_NAMES
            and current_relative / name not in exclusions
        ]
        paths.extend(current_path / name for name in directories)
        paths.extend(current_path / name for name in files)

    digest = hashlib.sha256()
    for path in sorted(
        paths,
        key=lambda path: path.relative_to(root).as_posix(),
    ):
        relative = path.relative_to(root).as_posix().encode()

        if path.is_symlink():
            target = os.readlink(path).encode()
            digest.update(b"symlink\0" + relative + b"\0" + target)
            continue

        if path.is_file():
            digest.update(b"file\0" + relative + b"\0")

            with path.open("rb") as file:
                for chunk in iter(lambda: file.read(65_536), b""):
                    digest.update(chunk)

    return digest.hexdigest()


def create_workspace(
    source: Path,
    *,
    sessions_root: Path | None = None,
) -> WorkspaceSnapshot:
    source = source.expanduser().resolve()
    normalized_sessions_root = (
        sessions_root.expanduser().resolve() if sessions_root else None
    )

    if not source.is_dir():
        raise NotADirectoryError(source)

    exclusions = _excluded_relative_paths(source, normalized_sessions_root)
    session_parent = Path(
        tempfile.mkdtemp(
            prefix="odessus-session-",
            dir=str(normalized_sessions_root)
            if normalized_sessions_root
            else None,
        )
    )
    workspace_root = session_parent / "workspace"

    shutil.copytree(
        source,
        workspace_root,
        symlinks=True,
        ignore=_copy_ignore(source, exclusions),
    )

    return WorkspaceSnapshot(
        source_root=source,
        workspace_root=workspace_root,
        source_hash=hash_tree(source, sessions_root=normalized_sessions_root),
        workspace_hash=hash_tree(workspace_root),
    )


def resolve_workspace_path(
    workspace_root: Path,
    relative_path: str,
) -> Path:
    root = workspace_root.expanduser().resolve()
    candidate = (root / relative_path).resolve(strict=False)

    try:
        candidate.relative_to(root)
    except ValueError as error:
        raise WorkspacePathError(
            f"path escapes workspace: {relative_path}"
        ) from error

    return candidate
