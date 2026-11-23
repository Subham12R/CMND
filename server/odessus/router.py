from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from odessus.models import WorkKind
from odessus.policy import classify_prompt_requirements


DEFAULT_ROUTER_BASE_URL = "http://127.0.0.1:1234/v1"
DEFAULT_ROUTER_TIMEOUT_SECONDS = 30.0
MAX_ROUTER_RESPONSE_BYTES = 64 * 1024


class RouterUnavailable(RuntimeError):
    """The local router could not produce a trusted advisory decision."""


@dataclass(frozen=True, slots=True)
class RouterCandidate:
    id: str
    name: str
    readiness: str


@dataclass(frozen=True, slots=True)
class RouterDecision:
    model: str
    base_url: str
    recommended_profile_id: str
    ranked_profile_ids: tuple[str, ...]
    rationale: str
    confidence: float
    eligible_profile_ids: tuple[str, ...]
    constraints: tuple[str, ...]

    def to_document(self) -> dict[str, object]:
        return {
            "model": self.model,
            "base_url": self.base_url,
            "recommended_profile_id": self.recommended_profile_id,
            "ranked_profile_ids": list(self.ranked_profile_ids),
            "rationale": self.rationale,
            "confidence": self.confidence,
            "eligible_profile_ids": list(self.eligible_profile_ids),
            "constraints": list(self.constraints),
        }


RequestJson = Callable[
    [str, str, Mapping[str, object] | None, float],
    Mapping[str, object],
]


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        if file is not None:
            file.close()
        raise HTTPError(
            request.full_url,
            code,
            "LM Studio router redirects are not allowed",
            headers,
            None,
        )


class LocalRouter:
    """Advisory CLI-profile router backed by a local LM Studio server."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float = DEFAULT_ROUTER_TIMEOUT_SECONDS,
        request_json: RequestJson | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("router timeout must be positive")
        selected_base_url = base_url or os.environ.get(
            "ODESSUS_ROUTER_BASE_URL", DEFAULT_ROUTER_BASE_URL
        )
        self.base_url = self._validate_base_url(selected_base_url)
        self.model = model or os.environ.get("ODESSUS_ROUTER_MODEL")
        self.timeout_seconds = timeout_seconds
        self._request_json = request_json or self._request_json_http

    def route(
        self,
        prompt: str,
        *,
        repository: Path,
        candidates: tuple[RouterCandidate, ...],
        model: str | None = None,
    ) -> RouterDecision:
        if not prompt.strip():
            raise ValueError("prompt must not be blank")
        if not repository.is_absolute():
            raise ValueError("repository must be absolute")

        eligible = tuple(
            candidate for candidate in candidates if candidate.readiness == "connected"
        )
        if not eligible:
            raise RouterUnavailable("no eligible connected agent profiles")

        if model is not None:
            model = model.strip()
            if not model or len(model) > 200:
                raise ValueError("router model must contain at most 200 characters")
        selected_model = model or self.model or self._discover_model()
        eligible_ids = tuple(candidate.id for candidate in eligible)
        payload: dict[str, object] = {
            "model": selected_model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are an advisory router for local coding-agent CLIs. "
                        "Select the best candidate profile for the task. "
                        "Return only the requested JSON object and never invent a profile id."
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "task": prompt,
                            "repository": str(repository),
                            "candidates": [
                                {"id": candidate.id, "name": candidate.name}
                                for candidate in eligible
                            ],
                        },
                        separators=(",", ":"),
                    ),
                },
            ],
            "temperature": 0,
            "max_tokens": 400,
            "stream": False,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "odessus_router_decision",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "recommended_profile_id": {"type": "string"},
                            "ranked_profile_ids": {
                                "type": "array",
                                "items": {"type": "string"},
                                "minItems": 1,
                            },
                            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                            "rationale": {"type": "string", "minLength": 1},
                        },
                        "required": [
                            "recommended_profile_id",
                            "ranked_profile_ids",
                            "confidence",
                            "rationale",
                        ],
                    },
                },
            },
        }
        response = self._request_json(
            "POST",
            f"{self.base_url}/chat/completions",
            payload,
            self.timeout_seconds,
        )
        raw_decision = self._response_content(response)
        parsed = self._parse_decision(raw_decision)
        recommended = parsed.get("recommended_profile_id")
        ranked = parsed.get("ranked_profile_ids")
        confidence = parsed.get("confidence")
        rationale = parsed.get("rationale")
        if (
            not isinstance(recommended, str)
            or not isinstance(ranked, list)
            or any(not isinstance(item, str) for item in ranked)
            or not isinstance(confidence, (int, float))
            or isinstance(confidence, bool)
            or not isinstance(rationale, str)
        ):
            raise RouterUnavailable("LM Studio returned an invalid router decision")
        if not 0 <= confidence <= 1 or not rationale.strip():
            raise RouterUnavailable("LM Studio returned an invalid router decision")
        ranked_ids = tuple(ranked)
        eligible_set = set(eligible_ids)
        if (
            recommended not in eligible_set
            or not ranked_ids
            or len(set(ranked_ids)) != len(ranked_ids)
            or any(profile_id not in eligible_set for profile_id in ranked_ids)
        ):
            raise RouterUnavailable("LM Studio selected a profile outside the eligible set")

        return RouterDecision(
            model=selected_model,
            base_url=self.base_url,
            recommended_profile_id=recommended,
            ranked_profile_ids=ranked_ids,
            rationale=rationale.strip()[:1_000],
            confidence=float(confidence),
            eligible_profile_ids=eligible_ids,
            constraints=("connected_profiles_only", "router_is_advisory"),
        )

    def available_models(self) -> tuple[str, ...]:
        response = self._request_json(
            "GET",
            f"{self.base_url}/models",
            None,
            self.timeout_seconds,
        )
        data = response.get("data")
        if not isinstance(data, list):
            raise RouterUnavailable("LM Studio returned no model list")
        model_ids: list[str] = []
        for item in data:
            model_id = item.get("id") if isinstance(item, Mapping) else None
            if not isinstance(model_id, str):
                continue
            normalized = model_id.strip()
            if normalized and normalized not in model_ids:
                model_ids.append(normalized)
        if not model_ids:
            raise RouterUnavailable("LM Studio returned no model list")
        return tuple(model_ids)

    def _discover_model(self) -> str:
        model_ids = self.available_models()
        if len(model_ids) != 1:
            raise RouterUnavailable(
                "set ODESSUS_ROUTER_MODEL when LM Studio exposes zero or multiple models"
            )
        return model_ids[0]

    @staticmethod
    def _response_content(response: Mapping[str, object]) -> object:
        choices = response.get("choices")
        if not isinstance(choices, list) or not choices:
            raise RouterUnavailable("LM Studio returned no router completion")
        first = choices[0]
        if not isinstance(first, Mapping):
            raise RouterUnavailable("LM Studio returned an invalid router completion")
        message = first.get("message")
        if not isinstance(message, Mapping):
            raise RouterUnavailable("LM Studio returned an invalid router message")
        content = message.get("content")
        if isinstance(content, Mapping):
            return content
        if isinstance(content, str) and content.strip():
            return content
        reasoning_content = message.get("reasoning_content")
        if isinstance(reasoning_content, Mapping):
            return reasoning_content
        if isinstance(reasoning_content, str) and reasoning_content.strip():
            return reasoning_content
        raise RouterUnavailable("LM Studio returned no router JSON")

    @staticmethod
    def _parse_decision(value: object) -> Mapping[str, object]:
        if isinstance(value, Mapping):
            return value
        if not isinstance(value, str):
            raise RouterUnavailable("LM Studio did not return valid JSON")
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as error:
            raise RouterUnavailable("LM Studio did not return valid JSON") from error
        if not isinstance(parsed, Mapping):
            raise RouterUnavailable("LM Studio did not return a JSON object")
        return parsed

    @staticmethod
    def _validate_base_url(value: str) -> str:
        parsed = urlsplit(value.rstrip("/"))
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("router base URL must be an HTTP(S) URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("router base URL must not contain credentials")
        if parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("router base URL must point to the local machine")
        return value.rstrip("/")

    @staticmethod
    def _request_json_http(
        method: str,
        url: str,
        payload: Mapping[str, object] | None,
        timeout: float,
    ) -> Mapping[str, object]:
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(
            url,
            data=body,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method=method,
        )
        try:
            with build_opener(ProxyHandler({}), _NoRedirectHandler()).open(
                request,
                timeout=timeout,
            ) as response:
                raw = response.read(MAX_ROUTER_RESPONSE_BYTES + 1)
        except (HTTPError, URLError, OSError) as error:
            raise RouterUnavailable("LM Studio local router request failed") from error
        if len(raw) > MAX_ROUTER_RESPONSE_BYTES:
            raise RouterUnavailable("LM Studio router response exceeded the limit")
        try:
            decoded = json.loads(raw)
        except json.JSONDecodeError as error:
            raise RouterUnavailable("LM Studio returned invalid JSON") from error
        if not isinstance(decoded, Mapping):
            raise RouterUnavailable("LM Studio returned a non-object response")
        return decoded


_WORK_KIND_AFFINITY: dict[WorkKind, tuple[str, ...]] = {
    WorkKind.READ_ONLY: ("claude", "gemini", "agy", "codex", "opencode", "pi"),
    WorkKind.WORKSPACE_EDIT: ("codex", "claude", "opencode", "pi", "agy", "gemini"),
    WorkKind.EXECUTION: ("opencode", "codex", "claude", "pi", "gemini", "agy"),
    WorkKind.NETWORK_SYNC: ("claude", "codex", "opencode", "gemini", "pi", "agy"),
}


def recommend_profile_for_prompt(
    prompt: str,
    candidates: tuple[RouterCandidate, ...],
    *,
    work_kind: WorkKind | None = None,
    focus_profile_id: str | None = None,
    focus_harness_name: str | None = None,
) -> RouterDecision:
    """Deterministically rank connected harnesses for a prompt, honoring operator focus."""
    eligible = tuple(c for c in candidates if c.readiness == "connected")
    if not eligible:
        raise RouterUnavailable("no eligible connected agent profiles")

    eligible_ids = tuple(c.id for c in eligible)
    resolved_kind = work_kind or classify_prompt_requirements(prompt).work_kind

    focused: RouterCandidate | None = None
    if focus_profile_id:
        focused = next((c for c in eligible if c.id == focus_profile_id), None)
    if focused is None and focus_harness_name:
        target = focus_harness_name.strip().lower()
        focused = next((c for c in eligible if target in c.name.lower()), None)

    affinity = _WORK_KIND_AFFINITY.get(
        resolved_kind,
        ("claude", "codex", "opencode", "pi", "gemini", "agy"),
    )

    def sort_key(candidate: RouterCandidate) -> tuple[int, int, str]:
        if focused is not None and candidate.id == focused.id:
            return (0, 0, candidate.name.lower())
        lower = candidate.name.lower()
        rank = next(
            (idx for idx, token in enumerate(affinity) if token in lower),
            len(affinity),
        )
        return (1, rank, lower)

    ordered = tuple(sorted(eligible, key=sort_key))
    recommended = ordered[0]
    if focused is not None and recommended.id == focused.id:
        confidence = 1.0
        rationale = f"Operator focused harness {recommended.name}."
    else:
        confidence = 0.85
        rationale = (
            f"Selected {recommended.name} for {resolved_kind.value} work "
            f"based on prompt policy classification."
        )

    return RouterDecision(
        model="deterministic-policy",
        base_url="local://policy",
        recommended_profile_id=recommended.id,
        ranked_profile_ids=tuple(c.id for c in ordered),
        rationale=rationale,
        confidence=confidence,
        eligible_profile_ids=eligible_ids,
        constraints=("connected_profiles_only", "deterministic_prompt_policy"),
    )


def recommend_pipeline_for_prompt(
    prompt: str,
    candidates: tuple[RouterCandidate, ...],
    *,
    custom_harnesses: tuple[str, ...] = (),
) -> tuple[RouterCandidate, ...]:
    """Select an ordered multi-harness consecutive pipeline from connected candidates."""
    eligible = tuple(c for c in candidates if c.readiness == "connected")
    if not eligible:
        raise RouterUnavailable("no eligible connected agent profiles")

    if custom_harnesses:
        selected: list[RouterCandidate] = []
        seen_ids: set[str] = set()
        for spec in custom_harnesses:
            token = spec.strip().lower()
            if not token:
                continue
            match = next(
                (
                    c
                    for c in eligible
                    if (c.id == spec.strip() or token in c.name.lower())
                    and c.id not in seen_ids
                ),
                None,
            )
            if match is not None:
                selected.append(match)
                seen_ids.add(match.id)
        if selected:
            return tuple(selected)

    role_order = (
        _WORK_KIND_AFFINITY[WorkKind.READ_ONLY][0],
        _WORK_KIND_AFFINITY[WorkKind.WORKSPACE_EDIT][0],
        _WORK_KIND_AFFINITY[WorkKind.EXECUTION][0],
    )
    pipeline: list[RouterCandidate] = []
    used: set[str] = set()
    for preferred in role_order:
        match = next(
            (c for c in eligible if preferred in c.name.lower() and c.id not in used),
            None,
        )
        if match is not None:
            pipeline.append(match)
            used.add(match.id)
    for c in eligible:
        if len(pipeline) >= 3:
            break
        if c.id not in used:
            pipeline.append(c)
            used.add(c.id)
    return tuple(pipeline)
