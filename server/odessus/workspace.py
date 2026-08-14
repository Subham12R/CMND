from __future__ import annotations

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


def hash_tree(root: Path) -> str:
    root = root.expanduser().resolve()

    if not root.is_dir():
        raise NotADirectoryError(root)

    digest = hashlib.sha256()

    paths = sorted(
        root.rglob("*"),
        key=lambda path: path.relative_to(root).as_posix(),
    )

    for path in paths:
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

    if not source.is_dir():
        raise NotADirectoryError(source)

    session_parent = Path(
        tempfile.mkdtemp(
            prefix="odessus-session-",
            dir=str(sessions_root) if sessions_root else None,
        )
    )
    workspace_root = session_parent / "workspace"

    shutil.copytree(
        source,
        workspace_root,
        symlinks=True,
    )

    return WorkspaceSnapshot(
        source_root=source,
        workspace_root=workspace_root,
        source_hash=hash_tree(source),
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
