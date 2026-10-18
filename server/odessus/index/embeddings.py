"""Embedding models and backends for the codebase index.

The default model is Google's EmbeddingGemma 2 (Apache-2.0, 768 dimensions
with Matryoshka truncation to 512/256/128, 8k-token context). It's served
locally, by default through LM Studio's OpenAI-compatible ``/v1/embeddings``
endpoint loading a GGUF build. Only loopback endpoints are accepted, so repo
text never leaves the machine.

Documents are embedded with ``title: none`` rather than their file path, so a
chunk's vector depends only on its content and can be cached by chunk id and
shared by every worktree, checkpoint, and path that contains it.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, replace
from typing import Callable, Mapping, Protocol, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


DEFAULT_EMBEDDINGS_BASE_URL = "http://127.0.0.1:1234/v1"
DEFAULT_EMBEDDINGS_MODEL = "text-embedding-embeddinggemma-2"
MAX_EMBEDDINGS_RESPONSE_BYTES = 32 * 1024 * 1024


class EmbeddingUnavailable(RuntimeError):
    """The embedding backend could not produce trustworthy vectors."""


class EmbeddingBackend(Protocol):
    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


@dataclass(frozen=True, slots=True)
class EmbeddingModel:
    name: str
    native_dimensions: int
    supported_dimensions: tuple[int, ...]
    dimensions: int
    query_prompt: str
    document_prompt: str
    backend_name: str = "lmstudio"

    @property
    def key(self) -> str:
        return f"{self.name}@{self.backend_name}/{self.dimensions}"

    def at(self, dimensions: int, *, backend_name: str | None = None) -> EmbeddingModel:
        if not 0 < dimensions <= self.native_dimensions:
            raise ValueError(f"dimensions must be between 1 and {self.native_dimensions}")
        return replace(
            self,
            dimensions=dimensions,
            backend_name=backend_name or self.backend_name,
        )

    def query_text(self, query: str) -> str:
        return self.query_prompt.format(query=query)

    def document_text(self, text: str) -> str:
        return self.document_prompt.format(text=text)


EMBEDDINGGEMMA_2 = EmbeddingModel(
    name="embeddinggemma-2",
    native_dimensions=768,
    supported_dimensions=(128, 256, 512, 768),
    dimensions=768,
    query_prompt="task: code retrieval | query: {query}",
    document_prompt="title: none | text: {text}",
)


def truncate_and_normalize(vector: Sequence[float], dimensions: int) -> list[float]:
    """Matryoshka truncation followed by L2 normalization (required after slicing)."""
    if len(vector) < dimensions:
        raise ValueError(f"vector has {len(vector)} dimensions, expected at least {dimensions}")
    head = [float(value) for value in vector[:dimensions]]
    if not all(math.isfinite(value) for value in head):
        raise ValueError("vector contains non-finite values")
    norm = math.sqrt(sum(value * value for value in head))
    if norm == 0.0:
        raise ValueError("vector has zero length")
    return [value / norm for value in head]


RequestJson = Callable[[str, Mapping[str, object], float], Mapping[str, object]]


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        if file is not None:
            file.close()
        raise HTTPError(request.full_url, code, "embedding redirects are not allowed", headers, None)


def _validate_local_base_url(value: str) -> str:
    parsed = urlsplit(value.rstrip("/"))
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("embeddings base URL must be an HTTP(S) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("embeddings base URL must not contain credentials")
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("embeddings base URL must point to the local machine")
    return value.rstrip("/")


class OpenAICompatibleEmbeddings:
    """Client for a local OpenAI-compatible embeddings server (e.g. LM Studio)."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float = 120.0,
        request_json: RequestJson | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout must be positive")
        self.base_url = _validate_local_base_url(
            base_url or os.environ.get("ODESSUS_EMBEDDINGS_BASE_URL", DEFAULT_EMBEDDINGS_BASE_URL)
        )
        self.model = model or os.environ.get("ODESSUS_EMBEDDINGS_MODEL", DEFAULT_EMBEDDINGS_MODEL)
        self.timeout_seconds = timeout_seconds
        self._request_json = request_json or self._request_json_http

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        response = self._request_json(
            f"{self.base_url}/embeddings",
            {"model": self.model, "input": list(texts)},
            self.timeout_seconds,
        )
        data = response.get("data")
        if not isinstance(data, list) or len(data) != len(texts):
            raise EmbeddingUnavailable("embeddings response has the wrong number of items")
        vectors: list[list[float] | None] = [None] * len(texts)
        for item in data:
            index = item.get("index") if isinstance(item, Mapping) else None
            embedding = item.get("embedding") if isinstance(item, Mapping) else None
            if (
                not isinstance(index, int)
                or not 0 <= index < len(texts)
                or vectors[index] is not None
                or not isinstance(embedding, list)
                or not embedding
                or not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in embedding)
            ):
                raise EmbeddingUnavailable("embeddings response item is malformed")
            vectors[index] = [float(value) for value in embedding]
        return [vector for vector in vectors if vector is not None]

    @staticmethod
    def _request_json_http(url: str, payload: Mapping[str, object], timeout: float) -> Mapping[str, object]:
        request = Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with build_opener(ProxyHandler({}), _NoRedirectHandler()).open(request, timeout=timeout) as response:
                raw = response.read(MAX_EMBEDDINGS_RESPONSE_BYTES + 1)
        except (HTTPError, URLError, OSError) as error:
            raise EmbeddingUnavailable("local embeddings request failed") from error
        if len(raw) > MAX_EMBEDDINGS_RESPONSE_BYTES:
            raise EmbeddingUnavailable("embeddings response exceeded the limit")
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError as error:
            raise EmbeddingUnavailable("embeddings server returned invalid JSON") from error
        if not isinstance(decoded, Mapping):
            raise EmbeddingUnavailable("embeddings server returned a non-object response")
        return decoded
