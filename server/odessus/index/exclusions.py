from __future__ import annotations

import fnmatch
import hashlib
from dataclasses import dataclass
from pathlib import PurePosixPath


# Bump when the built-in rules change so old views stop matching new ones.
EXCLUSION_RULES_VERSION = "1"

# Files that commonly hold credentials. They never enter a view, a checkpoint,
# or the index, even when tracked.
_SECRET_BASENAME_PATTERNS = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.keystore",
    "*.jks",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".pgpass",
)

IGNORE_FILE_NAME = ".odessusignore"


def is_secret_path(path: str) -> bool:
    name = PurePosixPath(path).name
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in _SECRET_BASENAME_PATTERNS)


@dataclass(frozen=True, slots=True)
class IgnoreRules:
    """A deliberately small subset of gitignore syntax.

    ``dir/`` excludes any directory with that name, a pattern containing ``/``
    is matched against the whole path from the root, and any other pattern is
    matched against every path component. ``!`` negation is not supported and
    such lines are ignored.
    """

    patterns: tuple[str, ...] = ()

    @classmethod
    def parse(cls, text: str) -> IgnoreRules:
        patterns = []
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("!"):
                continue
            patterns.append(line)
        return cls(tuple(patterns))

    @property
    def digest(self) -> str:
        material = "\n".join((f"rules-v{EXCLUSION_RULES_VERSION}", *self.patterns))
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def excludes(self, path: str) -> bool:
        parts = PurePosixPath(path).parts
        for pattern in self.patterns:
            if pattern.endswith("/"):
                name = pattern.rstrip("/")
                if "/" in name:
                    anchored = name.lstrip("/")
                    if path == anchored or path.startswith(anchored + "/"):
                        return True
                elif any(fnmatch.fnmatchcase(part, name) for part in parts[:-1]):
                    return True
            elif "/" in pattern:
                if fnmatch.fnmatchcase(path, pattern.lstrip("/")):
                    return True
            elif any(fnmatch.fnmatchcase(part, pattern) for part in parts):
                return True
        return False
