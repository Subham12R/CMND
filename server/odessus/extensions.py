from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from uuid import UUID


_EXTENSION_KINDS = {"skill", "mcp"}
_EXTENSION_STATUSES = {"registered", "unsupported", "applied", "failed"}
_MAX_NAME_LENGTH = 200
_MAX_VERSION_LENGTH = 100


@dataclass(frozen=True, slots=True)
class ExtensionManifest:
    id: UUID
    name: str
    version: str
    source_path: Path
    kind: str
    content_digest: str
    compatible_profile_kinds: tuple[str, ...]
    status: str = "registered"

    def validate(self) -> None:
        if not self.name.strip() or len(self.name) > _MAX_NAME_LENGTH:
            raise ValueError("extension name must contain 1-200 characters")
        if not self.version.strip() or len(self.version) > _MAX_VERSION_LENGTH:
            raise ValueError("extension version must contain 1-100 characters")
        if not self.source_path.is_absolute():
            raise ValueError("source_path must be absolute")
        if not self.source_path.is_file():
            raise ValueError("extension source_path must be an existing file")
        if self.kind not in _EXTENSION_KINDS:
            raise ValueError("extension kind must be skill or mcp")
        if self.status not in _EXTENSION_STATUSES:
            raise ValueError("invalid extension status")
        if len(self.content_digest) != 64 or any(
            character not in "0123456789abcdef" for character in self.content_digest
        ):
            raise ValueError("extension content_digest must be a sha256 hex digest")
        if not self.compatible_profile_kinds or any(
            not isinstance(profile_kind, str) or not profile_kind.strip()
            for profile_kind in self.compatible_profile_kinds
        ):
            raise ValueError("extension compatible_profile_kinds must not be empty")

    def to_document(self) -> dict[str, object]:
        return {
            "id": str(self.id),
            "name": self.name,
            "version": self.version,
            "source_path": str(self.source_path),
            "kind": self.kind,
            "content_digest": self.content_digest,
            "compatible_profile_kinds": list(self.compatible_profile_kinds),
            "status": self.status,
        }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65_536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _required_string(data: Mapping[str, object], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"extension {name} must be a non-empty string")
    return value


def load_extension_manifest(path: Path) -> ExtensionManifest:
    if not path.is_absolute():
        raise ValueError("manifest path must be absolute")
    manifest_path = path.expanduser().resolve()
    if not manifest_path.is_file():
        raise ValueError("manifest path must be an existing file")
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("extension manifest is not valid JSON") from error
    if not isinstance(data, Mapping):
        raise ValueError("extension manifest must be a JSON object")

    try:
        extension_id = UUID(_required_string(data, "id"))
    except ValueError as error:
        raise ValueError("extension id must be a UUID") from error
    source_value = _required_string(data, "source_path")
    source_path = Path(source_value).expanduser()
    if not source_path.is_absolute():
        raise ValueError("source_path must be absolute")
    source_path = source_path.resolve()
    if not source_path.is_file():
        raise ValueError("extension source_path must be an existing file")

    compatible = data.get("compatible_profile_kinds")
    if not isinstance(compatible, list) or any(
        not isinstance(item, str) or not item.strip() for item in compatible
    ):
        raise ValueError("compatible_profile_kinds must be a non-empty string list")

    manifest = ExtensionManifest(
        id=extension_id,
        name=_required_string(data, "name"),
        version=_required_string(data, "version"),
        source_path=source_path,
        kind=_required_string(data, "kind"),
        content_digest=_sha256(source_path),
        compatible_profile_kinds=tuple(compatible),
    )
    manifest.validate()
    return manifest
