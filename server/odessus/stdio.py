from __future__ import annotations

import base64
import binascii
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Callable, Mapping, Protocol
from uuid import UUID, uuid4

from odessus.control_plane import (
    ControlPlane,
    ControlPlaneUnavailable,
    LaunchRequest,
    StageSpec,
)
from odessus.host_capabilities import HostBackendReport
from odessus.control_store import (
    AgentCliProfileListResult,
    AgentCliProfileResult,
    ApprovalGrantResult,
    ApprovalRequestListResult,
    ApprovalRequestResult,
    ControlStore,
    ControlStoreHealth,
    ExtensionListResult,
    ExtensionResult,
    ManagedSessionListResult,
)
from odessus.agent_containers import (
    docker_option,
    sbx_option,
    start_runtime,
    startable_runtime,
)
from odessus.container_runtime import resolve_container_runtime
from odessus.evidence import verify_evidence
from odessus.extensions import ExtensionManifest, load_extension_manifest
from odessus.models import (
    AgentProfileReadiness,
    AgentCliProfile,
    ApprovalGrant,
    ApprovalStatus,
    CustomPolicyNeeds,
    ExecutionMode,
    ExecutionPreset,
    IsolationMode,
    ManagedSession,
    ManagedSessionState,
    NetworkAccess,
    OutputCursor,
    OutputPage,
    PolicyDecision,
    TaskRequirements,
)
from odessus.policy import classify_prompt_requirements, decide_with_preset
from odessus.profiles import ProfileService
from odessus.router import (
    LocalRouter,
    RouterCandidate,
    RouterUnavailable,
    recommend_profile_for_prompt,
)


PROTOCOL_VERSION = 1
MAX_REQUEST_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 64 * 1024
DEFAULT_SOCKET_DIRECTORY = Path.home() / ".odessus" / "postgres-socket"
DEFAULT_DATABASE = "odessus"
DEFAULT_SESSIONS_ROOT = Path.home() / ".odessus" / "sessions"
MAX_ACTIVE_SESSIONS = 4

_MCP_CONFIG_FACTORIES: tuple[tuple[str, Callable[[Path], Path]], ...] = (
    ("claude", lambda home: home / ".claude.json"),
    ("codex", lambda home: home / ".codex" / "config.toml"),
    ("pi", lambda home: home / ".pi" / "agent" / "mcp-cache.json"),
)


def _count_mcp_servers(name: str, path: Path) -> tuple[int, str | None]:
    """Count configured MCP servers in one agent config file.

    Returns (count, issue); issue is set only when the file exists but
    cannot be parsed, so a missing config is silently zero.
    """
    try:
        if path.suffix == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
            servers = (
                data.get("mcpServers", {})
                if path.name == ".claude.json"
                else data.get("servers", {})
            )
            return (len(servers) if isinstance(servers, Mapping) else 0, None)
        if path.suffix == ".toml":
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            servers = data.get("mcp_servers", {})
            return (len(servers) if isinstance(servers, Mapping) else 0, None)
    except FileNotFoundError:
        return (0, None)
    except (OSError, ValueError) as error:
        return (0, f"{name}: {path.name} unreadable ({type(error).__name__})")
    return (0, None)


class _SchemaResult(Protocol):
    available: bool
    reason: str | None


class _Store(Protocol):
    def initialize(self) -> _SchemaResult: ...

    def health(self) -> ControlStoreHealth: ...

    def get_agent_profile(self, profile_id: UUID) -> AgentCliProfileResult: ...

    def list_agent_profiles(self) -> AgentCliProfileListResult: ...

    def save_agent_profile(self, profile: AgentCliProfile) -> AgentCliProfileResult: ...

    def list_managed_sessions(self) -> ManagedSessionListResult: ...

    def delete_managed_session(self, session_id: UUID) -> ManagedSessionResult: ...

    def list_pending_approvals(self, *, now: datetime) -> ApprovalRequestListResult: ...

    def get_approval_request(self, request_id: UUID) -> ApprovalRequestResult: ...

    def expire_approval_request(
        self,
        request_id: UUID,
        *,
        now: datetime,
    ) -> ApprovalRequestResult: ...

    def deny_approval_request(self, request_id: UUID, reason: str) -> ApprovalRequestResult: ...

    def approve_approval_request(self, grant: ApprovalGrant) -> ApprovalGrantResult: ...

    def list_extensions(self) -> ExtensionListResult: ...

    def save_extension(self, extension: ExtensionManifest) -> ExtensionResult: ...


_GIT_CONTEXT_FIELDS = (
    "head_commit",
    "head_branch",
    "base_ref",
    "base_commit",
    "merge_base",
    "dirty",
)
_MAX_EVIDENCE_FILE_BYTES = 256 * 1024
# Base64 inflates by 4/3; stays well inside the 64 KiB response bound.
_TERMINAL_PAGE_BYTES = 24 * 1024
_MAX_EVIDENCE_PATHS = 100
_MAX_EVIDENCE_PATH = 160


def _read_bounded_json(path: Path) -> object:
    """Parse a small evidence JSON file, or return ``None``."""
    try:
        with path.open("rb") as handle:
            data = handle.read(_MAX_EVIDENCE_FILE_BYTES + 1)
    except OSError:
        return None
    if len(data) > _MAX_EVIDENCE_FILE_BYTES:
        return None
    try:
        return json.loads(data)
    except ValueError:
        return None


class StdioAdapter:
    """Small, versioned JSON-lines boundary for local operator adapters."""

    def __init__(
        self,
        store: _Store,
        *,
        profile_service: ProfileService | None = None,
        control_plane: ControlPlane | None = None,
        sessions_root: Path = DEFAULT_SESSIONS_ROOT,
        startup_reason: str | None = None,
        router: LocalRouter | None = None,
    ) -> None:
        self._store = store
        self._profiles = profile_service or ProfileService()
        self._control_plane = control_plane or ControlPlane(
            store=store,
            sessions_root=sessions_root,
            profile_service=self._profiles,
            max_active_sessions=MAX_ACTIVE_SESSIONS,
        )
        self._startup_reason = startup_reason
        self._router: LocalRouter | None = router
        self._router_reason: str | None = None
        if self._router is None:
            try:
                self._router = LocalRouter()
            except ValueError as error:
                self._router_reason = str(error)

    def close(self) -> None:
        """Stop owned sessions before the adapter process exits."""
        self._control_plane.shutdown()

    def handle_line(self, line: str) -> dict[str, object]:
        if len(line.encode("utf-8")) > MAX_REQUEST_BYTES:
            return self._error(None, "request_too_large", "request exceeds 64 KiB")
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            return self._error(None, "invalid_json", "request is not valid JSON")
        if not isinstance(request, Mapping):
            return self._error(None, "invalid_request", "request must be a JSON object")
        return self.handle(request)

    def handle(self, request: Mapping[str, object]) -> dict[str, object]:
        request_id = request.get("id")
        if request.get("version") != PROTOCOL_VERSION:
            return self._error(
                request_id,
                "unsupported_version",
                f"protocol version must be {PROTOCOL_VERSION}",
            )
        if not isinstance(request_id, str) or not request_id.strip():
            return self._error(None, "invalid_request", "id must be a non-empty string")
        method = request.get("method")
        if not isinstance(method, str):
            return self._error(request_id, "invalid_request", "method must be a string")
        unknown_fields = set(request) - {"version", "id", "method", "params"}
        if unknown_fields:
            return self._error(request_id, "invalid_request", "request contains unknown fields")
        params = request.get("params", {})
        if not isinstance(params, Mapping):
            return self._error(request_id, "invalid_request", "params must be an object")
        if method in {"ping", "health", "overview", "profiles", "stats", "router_models",
                      "container_runtime", "runtime_start", "store_start"} and params:
            return self._error(request_id, "invalid_request", "params are not supported for this method")

        try:
            if method == "ping":
                result: object = {"protocol_version": PROTOCOL_VERSION}
            elif method == "health":
                result = self._health()
            elif method == "overview":
                result = self._overview()
            elif method == "stats":
                result = self._stats()
            elif method == "store_start":
                result = self._store_start()
            elif method == "router_models":
                result = self._router_models()
            elif method == "profiles":
                result = self._profiles_document()
            elif method == "route":
                result = self._route(params)
            elif method == "profile_probe":
                result = self._profile_probe(params)
            elif method == "profile_connect":
                result = self._profile_connect(params)
            elif method == "profile_custom":
                result = self._profile_custom(params)
            elif method == "approvals":
                result = self._approvals_document()
            elif method == "approval_decide":
                result = self._approval_decide(params)
            elif method == "extensions":
                result = self._extensions_document()
            elif method == "extension_register":
                result = self._extension_register(params)
            elif method == "sessions":
                result = self._sessions_document()
            elif method == "session_launch":
                result = self._session_launch(params)
            elif method == "session_launch_pipeline":
                result = self._session_launch_pipeline(params)
            elif method == "session_cancel":
                result = self._session_cancel(params)
            elif method == "session_delete":
                result = self._session_delete(params)
            elif method == "isolation_options":
                result = self._isolation_options(params)
            elif method == "container_runtime":
                result = self._container_runtime()
            elif method == "runtime_start":
                result = self._runtime_start()
            elif method == "session_add_agent":
                result = self._session_add_agent(params)
            elif method == "session_close_agent":
                result = self._session_close_agent(params)
            elif method == "session_stage_close":
                result = self._session_stage_close(params)
            elif method == "session_panes":
                result = self._session_panes(params)
            elif method == "session_memory":
                result = self._session_memory(params)
            elif method == "policy_evaluate":
                result = self._policy_evaluate(params)
            elif method == "terminal_read":
                result = self._terminal_read(params)
            elif method == "terminal_write":
                result = self._terminal_write(params)
            elif method == "terminal_resize":
                result = self._terminal_resize(params)
            elif method == "session_evidence":
                result = self._session_evidence(params)
            elif method == "read_session_output":
                result = self._read_session_output(params)
            else:
                return self._error(request_id, "unknown_method", f"unknown method: {method}")
        except Exception:
            # The adapter must not leak database or filesystem details to the UI.
            return self._error(request_id, "adapter_failure", "control-plane request failed")

        response: dict[str, object] = {
            "version": PROTOCOL_VERSION,
            "id": request_id,
            "ok": True,
            "result": result,
        }
        if self._encoded_size(response) > MAX_RESPONSE_BYTES:
            return self._error(request_id, "response_too_large", "response exceeds 64 KiB")
        return response

    def _ensure_store_initialized(self) -> None:
        if self._startup_reason is None:
            return
        try:
            schema = self._store.initialize()
        except Exception:
            return
        if getattr(schema, "available", False):
            self._startup_reason = None

    def _health(self) -> dict[str, object]:
        self._ensure_store_initialized()
        health = self._store.health()
        return {
            "status": "ready" if health.available and not self._startup_reason else "unavailable",
            "database": health.database,
            "vector_version": health.vector_version,
            "reason": self._startup_reason or health.reason,
        }

    def _store_start(self) -> dict[str, object]:
        health = self._store.health()
        if health.available:
            schema = self._store.initialize()
            if getattr(schema, "available", False):
                self._startup_reason = None
                return {"status": "ready"}
            return {
                "status": "blocked",
                "reason": getattr(schema, "reason", None) or "PostgreSQL schema initialization failed",
            }
        brew = shutil.which("brew")
        if brew is None:
            for candidate in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew"):
                if Path(candidate).is_file():
                    brew = candidate
                    break
        if brew is None:
            return {
                "status": "blocked",
                "reason": "Homebrew not found; start PostgreSQL 17 manually with brew services start postgresql@17",
            }
        try:
            completed = subprocess.run(
                [brew, "services", "start", "postgresql@17"],
                capture_output=True,
                text=True,
                timeout=15.0,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            return {"status": "blocked", "reason": f"Failed to start PostgreSQL 17: {error}"}
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip().splitlines()
            suffix = f": {detail[0][:200]}" if detail else ""
            return {"status": "blocked", "reason": f"brew services start postgresql@17 failed{suffix}"}
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline:
            if self._store.health().available:
                break
            time.sleep(0.25)
        schema = self._store.initialize()
        if getattr(schema, "available", False):
            self._startup_reason = None
            return {"status": "ready"}
        return {
            "status": "blocked",
            "reason": getattr(schema, "reason", None) or "PostgreSQL control store did not become ready in time",
        }

    def _profiles_document(self) -> dict[str, object]:
        profiles_by_id: dict[UUID, AgentCliProfile] = {}
        for item in self._profiles.discover():
            draft = self._profiles.draft(item)
            stored = self._store.get_agent_profile(draft.id)
            profile = stored.profile if stored.available and stored.profile else draft
            upgraded = self._profiles.upgrade_default_launch_template(profile)
            if upgraded != profile:
                saved = self._store.save_agent_profile(upgraded)
                if not saved.available or saved.profile is None:
                    return {
                        "status": "unavailable",
                        "reason": saved.reason or "agent profile could not be updated",
                    }
                profile = saved.profile
            profiles_by_id[profile.id] = profile

        list_profiles = getattr(self._store, "list_agent_profiles", None)
        if callable(list_profiles):
            stored_profiles = list_profiles()
            if not stored_profiles.available or stored_profiles.reason:
                return {
                    "status": "unavailable",
                    "reason": stored_profiles.reason or "control store unavailable",
                }
            for profile in stored_profiles.profiles:
                profiles_by_id[profile.id] = profile
        return {
            "status": "ready",
            "profiles": [
                self._profile_document(profile)
                for profile in profiles_by_id.values()
            ],
        }

    def _router_models(self) -> dict[str, object]:
        if self._router is None:
            return {
                "status": "unavailable",
                "reason": self._router_reason or "local router configuration is unavailable",
            }
        try:
            models = self._router.available_models()
        except RouterUnavailable as error:
            return {"status": "unavailable", "reason": str(error)[:300]}
        active_model = self._router.model
        if active_model is None and len(models) == 1:
            active_model = models[0]
        return {
            "status": "ready",
            "models": list(models),
            "active_model": active_model,
        }

    def _route(self, params: Mapping[str, object]) -> dict[str, object]:
        required = {"repository", "prompt"}
        if not required.issubset(params) or set(params) - required - {"model"}:
            return {
                "status": "blocked",
                "reason": "repository and prompt are required",
            }
        repository = params["repository"]
        prompt = params["prompt"]
        model = params.get("model")
        if not isinstance(repository, str):
            return {"status": "blocked", "reason": "repository must be a path"}
        if not isinstance(prompt, str):
            return {"status": "blocked", "reason": "prompt must be a string"}
        if model is not None and (
            not isinstance(model, str) or not model.strip() or len(model) > 200
        ):
            return {"status": "blocked", "reason": "model must contain at most 200 characters"}
        try:
            repository_path = Path(repository).expanduser().resolve()
            if not repository_path.is_dir():
                return {"status": "blocked", "reason": "repository must be an existing directory"}
            if self._router is None:
                return {
                    "status": "unavailable",
                    "reason": self._router_reason or "local router configuration is unavailable",
                }
            profiles = self._profiles_document()
            if profiles.get("status") != "ready":
                return {
                    "status": "unavailable",
                    "reason": str(profiles.get("reason") or "profile discovery is unavailable"),
                }
            profile_documents = profiles.get("profiles")
            if not isinstance(profile_documents, list):
                return {"status": "unavailable", "reason": "profile discovery returned invalid data"}
            candidates = tuple(
                RouterCandidate(
                    id=str(profile["id"]),
                    name=str(profile["name"]),
                    readiness="connected",
                )
                for profile in profile_documents
                if self._is_runnable_connected_profile(profile)
            )
            decision = self._router.route(
                prompt,
                repository=repository_path,
                candidates=candidates,
                model=model.strip() if isinstance(model, str) else None,
            )
            selected = next(
                (
                    profile
                    for profile in profile_documents
                    if isinstance(profile, Mapping)
                    and profile.get("id") == decision.recommended_profile_id
                ),
                None,
            )
            if selected is None:
                return {
                    "status": "unavailable",
                    "reason": "router selected an unknown profile",
                }
            if selected.get("readiness") != "connected":
                return {
                    "status": "unavailable",
                    "reason": "router selected an ineligible profile",
                }
            return {
                "status": "ready",
                "decision": decision.to_document(),
                "profile": selected,
            }
        except RouterUnavailable as error:
            return {"status": "unavailable", "reason": str(error)[:300]}
        except (OSError, ValueError, TypeError):
            return {"status": "blocked", "reason": "router request could not be prepared"}

    @staticmethod
    def _is_runnable_connected_profile(profile: object) -> bool:
        if not isinstance(profile, Mapping):
            return False
        if profile.get("readiness") != "connected":
            return False
        executable = profile.get("executable")
        if not isinstance(executable, str):
            return False
        path = Path(executable).expanduser()
        return path.is_absolute() and path.is_file() and os.access(path, os.X_OK)

    def _profile_probe(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) != {"profile_id"}:
            return {"status": "blocked", "reason": "profile_id is required"}
        profile = self._profile_for_action(params)
        if isinstance(profile, dict):
            return profile
        probed = self._profiles.probe(profile)
        return self._save_profile_result(probed)

    def _profile_connect(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) != {"profile_id", "operator_confirmation"}:
            return {
                "status": "blocked",
                "reason": "profile_id and operator_confirmation are required",
            }
        if params["operator_confirmation"] is not True:
            return {
                "status": "blocked",
                "reason": "operator confirmation is required",
            }
        profile = self._profile_for_action(params)
        if isinstance(profile, dict):
            return profile
        try:
            connected = self._profiles.connect(
                profile,
                operator_confirmation=True,
            )
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}
        return self._save_profile_result(connected)

    def _profile_custom(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) != {"path", "launch_args"}:
            return {
                "status": "blocked",
                "reason": "path and launch_args are required",
            }
        raw_path = params["path"]
        raw_launch_args = params["launch_args"]
        if not isinstance(raw_path, str) or not raw_path.strip():
            return {"status": "blocked", "reason": "path must be a string"}
        if not isinstance(raw_launch_args, list) or any(
            not isinstance(argument, str) for argument in raw_launch_args
        ):
            return {
                "status": "blocked",
                "reason": "launch_args must be a string list",
            }
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            return {"status": "blocked", "reason": "path must be absolute"}
        try:
            profile = self._profiles.custom(
                path,
                launch_args=tuple(raw_launch_args),
            )
        except (OSError, ValueError) as error:
            return {"status": "blocked", "reason": str(error)}
        return self._save_profile_result(profile)

    def _approvals_document(self) -> dict[str, object]:
        approvals = self._store.list_pending_approvals(now=datetime.now(timezone.utc))
        if not approvals.available or approvals.reason:
            return {
                "status": "unavailable",
                "reason": approvals.reason or "control store unavailable",
            }
        sessions = self._store.list_managed_sessions()
        if not sessions.available or sessions.reason:
            return {
                "status": "unavailable",
                "reason": sessions.reason or "control store unavailable",
            }
        session_by_id = {session.id: session for session in sessions.sessions}
        documents: list[dict[str, object]] = []
        for request in approvals.requests:
            session = session_by_id.get(request.session_id)
            requesting_agent = "unknown"
            if session is not None:
                profile = self._store.get_agent_profile(session.profile_id)
                if profile.available and profile.profile is not None:
                    requesting_agent = profile.profile.display_name
            documents.append(
                {
                    "id": str(request.id),
                    "session_id": str(request.session_id),
                    "requesting_agent": requesting_agent,
                    "capability": request.capability.value,
                    "scope": dict(request.scope),
                    "justification": request.justification,
                    "requested_at": request.requested_at.isoformat(),
                    "expires_at": request.expires_at.isoformat(),
                    "status": request.status.value,
                }
            )
        return {"status": "ready", "approvals": documents}

    def _approval_decide(self, params: Mapping[str, object]) -> dict[str, object]:
        required = {"request_id", "decision", "reason"}
        if set(params) != required:
            return {
                "status": "blocked",
                "reason": "request_id, decision, and reason are required",
            }
        raw_request_id = params["request_id"]
        decision = params["decision"]
        reason = params["reason"]
        if not isinstance(raw_request_id, str):
            return {"status": "blocked", "reason": "request_id must be a UUID"}
        if decision not in {"approve", "deny"}:
            return {"status": "blocked", "reason": "decision must be approve or deny"}
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            return {
                "status": "blocked",
                "reason": "reason must contain at most 500 characters",
            }
        try:
            request_id = UUID(raw_request_id)
        except ValueError:
            return {"status": "blocked", "reason": "request_id must be a UUID"}

        loaded = self._store.get_approval_request(request_id)
        if not loaded.available:
            return {
                "status": "unavailable",
                "reason": loaded.reason or "control store unavailable",
            }
        request = loaded.request
        if request is None:
            return {"status": "blocked", "reason": "approval request not found"}
        now = datetime.now(timezone.utc)
        if request.status != ApprovalStatus.PENDING:
            return {"status": "blocked", "reason": "approval request is not pending"}
        if request.is_expired(now):
            expired = self._store.expire_approval_request(request.id, now=now)
            if not expired.available:
                return {
                    "status": "unavailable",
                    "reason": expired.reason or "control store unavailable",
                }
            return {"status": "blocked", "reason": "approval request expired"}

        if decision == "deny":
            denied = self._store.deny_approval_request(request.id, reason)
            if not denied.available:
                return {
                    "status": "unavailable",
                    "reason": denied.reason or "control store unavailable",
                }
            if denied.reason:
                return {"status": "blocked", "reason": denied.reason}
            return {"status": "ready", "request_id": str(request.id), "decision": "denied"}

        grant = ApprovalGrant(
            id=uuid4(),
            request_id=request.id,
            session_id=request.session_id,
            scope=dict(request.scope),
            expires_at=request.expires_at,
            decision_at=now,
        )
        try:
            approved = self._store.approve_approval_request(grant)
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}
        if not approved.available:
            return {
                "status": "unavailable",
                "reason": approved.reason or "control store unavailable",
            }
        if approved.reason:
            return {"status": "blocked", "reason": approved.reason}
        return {"status": "ready", "request_id": str(request.id), "decision": "approved"}

    def _extensions_document(self) -> dict[str, object]:
        extensions = self._extension_listing()
        if extensions is None:
            return {
                "status": "unavailable",
                "reason": "extension registry is unavailable",
            }
        if not extensions.available or extensions.reason:
            return {
                "status": "unavailable",
                "reason": extensions.reason or "control store unavailable",
            }
        return {
            "status": "ready",
            "extensions": [self._extension_document(extension) for extension in extensions.extensions],
        }

    def _extension_register(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) != {"manifest_path"}:
            return {"status": "blocked", "reason": "manifest_path is required"}
        raw_path = params["manifest_path"]
        if not isinstance(raw_path, str) or not raw_path.strip():
            return {"status": "blocked", "reason": "manifest_path must be a string"}
        path = Path(raw_path).expanduser()
        if not path.is_absolute():
            return {"status": "blocked", "reason": "manifest_path must be absolute"}
        try:
            extension = load_extension_manifest(path)
        except (OSError, ValueError) as error:
            return {"status": "blocked", "reason": str(error)}
        save_extension = getattr(self._store, "save_extension", None)
        if not callable(save_extension):
            return {
                "status": "unavailable",
                "reason": "extension registry is unavailable",
            }
        saved = save_extension(extension)
        if not saved.available:
            return {
                "status": "unavailable",
                "reason": saved.reason or "control store unavailable",
            }
        if saved.extension is None:
            return {"status": "unavailable", "reason": "extension was not registered"}
        return {"status": "ready", "extension": self._extension_document(saved.extension)}

    @staticmethod
    def _extension_document(extension: ExtensionManifest) -> dict[str, object]:
        return {
            "id": str(extension.id),
            "name": extension.name,
            "version": extension.version,
            "source_path": str(extension.source_path),
            "kind": extension.kind,
            "content_digest": extension.content_digest,
            "compatible_profile_kinds": list(extension.compatible_profile_kinds),
            "status": extension.status,
        }

    def _profile_for_action(
        self,
        params: Mapping[str, object],
    ) -> AgentCliProfile | dict[str, object]:
        raw_id = params.get("profile_id")
        if not isinstance(raw_id, str):
            return {"status": "blocked", "reason": "profile_id must be a UUID"}
        try:
            profile_id = UUID(raw_id)
        except ValueError:
            return {"status": "blocked", "reason": "profile_id must be a UUID"}

        stored = self._store.get_agent_profile(profile_id)
        if not stored.available:
            return {
                "status": "unavailable",
                "reason": stored.reason or "control store unavailable",
            }
        if stored.profile is not None:
            upgraded = self._profiles.upgrade_default_launch_template(
                stored.profile
            )
            if upgraded != stored.profile:
                saved = self._store.save_agent_profile(upgraded)
                if not saved.available or saved.profile is None:
                    return {
                        "status": "unavailable",
                        "reason": saved.reason or "agent profile could not be updated",
                    }
                return saved.profile
            return stored.profile

        discovered = self._profiles.discover()
        discovered_profile = next(
            (
                item
                for item in discovered
                if self._profiles.draft(item).id == profile_id
            ),
            None,
        )
        if discovered_profile is None:
            return {"status": "blocked", "reason": "profile was not discovered"}
        return self._profiles.draft(discovered_profile)

    def _save_profile_result(self, profile: AgentCliProfile) -> dict[str, object]:
        saved = self._store.save_agent_profile(profile)
        if not saved.available:
            return {
                "status": "unavailable",
                "reason": saved.reason or "control store unavailable",
            }
        if saved.profile is None:
            return {"status": "unavailable", "reason": "profile was not saved"}
        return {"status": "ready", "profile": self._profile_document(saved.profile)}

    @staticmethod
    def _profile_document(profile: AgentCliProfile) -> dict[str, object]:
        # A stored "connected" profile whose binary was removed or upgraded
        # away cannot launch; never present it as ready.
        missing = (
            profile.readiness
            in {AgentProfileReadiness.CONNECTED, AgentProfileReadiness.EXECUTABLE_READY}
            and not profile.executable.exists()
        )
        return {
            "id": str(profile.id),
            "name": profile.display_name,
            "executable": str(profile.executable),
            "readiness": "unavailable" if missing else profile.readiness.value,
            "missing": missing,
        }

    @staticmethod
    def _session_document(session: ManagedSession) -> dict[str, object]:
        return {
            "id": str(session.id),
            "profile_id": str(session.profile_id),
            "repository": str(session.repository),
            "workspace": str(session.workspace),
            "prompt_digest": session.prompt_digest,
            "execution_mode": session.execution_mode.value,
            "isolation_mode": session.isolation_mode.value,
            "state": session.state.value,
            "process_id": session.process_id,
            "evidence_directory": str(session.evidence_directory),
            "created_at": session.created_at.isoformat() if session.created_at else None,
        }

    @staticmethod
    def _decision_document(decision: PolicyDecision) -> dict[str, object]:
        return {
            "selected_tier": decision.selected_tier.value,
            "selected_backend": decision.selected_backend.value,
            "execution_mode": decision.execution_mode.value,
            "isolation_mode": decision.isolation_mode.value,
            "reasons": list(decision.reasons),
            "denied_capabilities": list(decision.denied_capabilities),
            "approval_required": decision.approval_required,
        }

    def _sessions_document(self) -> dict[str, object]:
        try:
            sessions = self._control_plane.list_sessions()
        except ControlPlaneUnavailable as error:
            return {"status": "unavailable", "reason": str(error)}
        except ValueError:
            return {"status": "unavailable", "reason": "stored session state is invalid"}
        return {
            "status": "ready",
            "sessions": [self._session_document(session) for session in sessions],
        }

    @staticmethod
    def _parse_custom_needs(
        raw: object,
        *,
        preset_fallback: str = "auto_route",
        sbx_mode_fallback: str = "direct_mount",
    ) -> CustomPolicyNeeds | None:
        if raw is None and preset_fallback == "auto_route" and sbx_mode_fallback == "direct_mount":
            return None
        if raw is not None and not isinstance(raw, Mapping):
            raise ValueError("custom_needs must be an object")
        data = raw or {}
        preset_str = str(data.get("preset", preset_fallback))
        preset = ExecutionPreset(preset_str)
        sbx_mode = str(data.get("sbx_mode", sbx_mode_fallback))
        focus_pid = None
        if data.get("focus_profile_id"):
            focus_pid = UUID(str(data["focus_profile_id"]))
        focus_name = (
            str(data["focus_harness_name"])
            if isinstance(data.get("focus_harness_name"), str)
            else None
        )
        raw_hosts = data.get("allow_hosts", ())
        if not isinstance(raw_hosts, (list, tuple)) or any(
            not isinstance(h, str) for h in raw_hosts
        ):
            raise ValueError("allow_hosts must be a list of strings")
        raw_pipe = data.get("pipeline_harnesses", ())
        if not isinstance(raw_pipe, (list, tuple)) or any(
            not isinstance(p, str) for p in raw_pipe
        ):
            raise ValueError("pipeline_harnesses must be a list of strings")
        dur = data.get("max_duration_seconds")
        mem = data.get("max_memory_mb")
        needs = CustomPolicyNeeds(
            preset=preset,
            focus_profile_id=focus_pid,
            focus_harness_name=focus_name,
            allow_hosts=tuple(h.strip() for h in raw_hosts if h.strip()),
            max_duration_seconds=dur if isinstance(dur, int) and not isinstance(dur, bool) else None,
            max_memory_mb=mem if isinstance(mem, int) and not isinstance(mem, bool) else None,
            sbx_mode=sbx_mode,
            pipeline_harnesses=tuple(p.strip() for p in raw_pipe if p.strip()),
        )
        needs.validate()
        return needs

    def _session_launch(self, params: Mapping[str, object]) -> dict[str, object]:
        self._ensure_store_initialized()
        required = {"profile_id", "repository", "prompt", "trusted_host_confirmation"}
        optional = {
            "router_decision",
            "stream",
            "interactive",
            "cols",
            "rows",
            "isolation",
            "preset",
            "sbx_mode",
            "custom_needs",
        }
        if not required.issubset(params) or set(params) - required - optional:
            return {
                "status": "blocked",
                "reason": "profile_id, repository, prompt, and trusted_host_confirmation are required",
            }
        raw_profile_id = params["profile_id"]
        repository = params["repository"]
        prompt = params["prompt"]
        confirmation = params["trusted_host_confirmation"]
        raw_router_decision = params.get("router_decision")
        stream = params.get("stream", False)
        if not isinstance(stream, bool):
            return {"status": "blocked", "reason": "stream must be boolean"}
        interactive = params.get("interactive", False)
        if not isinstance(interactive, bool):
            return {"status": "blocked", "reason": "interactive must be boolean"}
        isolation = params.get("isolation", "trusted_host")
        if isolation not in {"trusted_host", "docker", "docker_sandbox"}:
            return {
                "status": "blocked",
                "reason": "isolation must be trusted_host, docker, or docker_sandbox",
            }
        preset = params.get("preset", "auto_route")
        if not isinstance(preset, str) or preset not in {e.value for e in ExecutionPreset}:
            return {"status": "blocked", "reason": "invalid preset"}
        sbx_mode = params.get("sbx_mode", "direct_mount")
        if not isinstance(sbx_mode, str) or sbx_mode not in {"direct_mount", "clone"}:
            return {"status": "blocked", "reason": "sbx_mode must be direct_mount or clone"}
        cols, rows = params.get("cols", 120), params.get("rows", 32)
        if not isinstance(cols, int) or not isinstance(rows, int) or isinstance(cols, bool) or isinstance(rows, bool):
            return {"status": "blocked", "reason": "cols and rows must be integers"}
        if raw_router_decision is not None and not isinstance(raw_router_decision, Mapping):
            return {"status": "blocked", "reason": "router_decision must be an object"}
        if not isinstance(raw_profile_id, str):
            return {"status": "blocked", "reason": "profile_id must be a UUID"}
        if not isinstance(repository, str):
            return {"status": "blocked", "reason": "repository must be a path"}
        if not isinstance(prompt, str):
            return {"status": "blocked", "reason": "prompt must be a string"}
        if not isinstance(confirmation, bool):
            return {
                "status": "blocked",
                "reason": "trusted_host_confirmation must be boolean",
            }
        try:
            profile_id = UUID(raw_profile_id)
            custom_needs = self._parse_custom_needs(
                params.get("custom_needs"),
                preset_fallback=preset,
                sbx_mode_fallback=sbx_mode,
            )
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}

        if isolation == "trusted_host":
            requirements = TaskRequirements(
                network=NetworkAccess.HOST_DEFAULT,
                agent_cli=True,
                max_duration_seconds=(
                    custom_needs.max_duration_seconds
                    if custom_needs and custom_needs.max_duration_seconds
                    else 30
                ),
                max_memory_mb=(
                    custom_needs.max_memory_mb
                    if custom_needs and custom_needs.max_memory_mb
                    else 256
                ),
            )
        else:
            requirements = classify_prompt_requirements(
                prompt, custom_needs=custom_needs
            ).requirements

        try:
            launched = self._control_plane.launch_session(
                LaunchRequest(
                    profile_id=profile_id,
                    repository=Path(repository),
                    prompt=prompt,
                    requirements=requirements,
                    router_decision=(
                        dict(raw_router_decision)
                        if isinstance(raw_router_decision, Mapping)
                        else None
                    ),
                    stream=stream,
                    interactive=interactive,
                    isolation=isolation,
                    cols=cols,
                    rows=rows,
                    preset=preset,
                    sbx_mode=sbx_mode,
                    custom_needs=custom_needs,
                    # A person at a terminal works longer than a headless run.
                    **({"timeout_seconds": 8 * 3600.0} if interactive else {}),
                ),
                trusted_host_confirmation=confirmation,
            )
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}

        document: dict[str, object] = {"status": launched.status}
        if launched.reason:
            document["reason"] = launched.reason
        if launched.session is not None:
            document["session"] = self._session_document(launched.session)
        if launched.decision is not None:
            document["decision"] = self._decision_document(launched.decision)
        return document

    def _terminal_session_id(self, params: Mapping[str, object]) -> UUID | dict[str, object]:
        raw = params.get("session_id")
        if not isinstance(raw, str):
            return {"status": "blocked", "reason": "session_id must be a UUID"}
        try:
            return UUID(raw)
        except ValueError:
            return {"status": "blocked", "reason": "session_id must be a UUID"}

    @staticmethod
    def _pane(params: Mapping[str, object]) -> str | None:
        pane = params.get("pane", "0")
        if not isinstance(pane, str) or not pane.isdigit() or len(pane) > 3:
            return None
        return pane

    def _terminal_read(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) - {"pane"} != {"session_id", "cursor"}:
            return {"status": "blocked", "reason": "session_id and cursor are required"}
        session_id = self._terminal_session_id(params)
        if isinstance(session_id, dict):
            return session_id
        cursor = params["cursor"]
        if not isinstance(cursor, int) or isinstance(cursor, bool) or cursor < 0:
            return {"status": "blocked", "reason": "cursor must be a non-negative integer"}
        pane = self._pane(params)
        if pane is None:
            return {"status": "blocked", "reason": "pane must be a pane id"}
        try:
            data, next_cursor, ended = self._control_plane.read_terminal(
                session_id, cursor, _TERMINAL_PAGE_BYTES, pane
            )
        except ControlPlaneUnavailable as error:
            return {"status": "unavailable", "reason": str(error)}
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}
        return {
            "status": "ready",
            "data": base64.b64encode(data).decode("ascii"),
            "cursor": next_cursor,
            "ended": ended,
        }

    def _terminal_write(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) - {"pane"} != {"session_id", "data"}:
            return {"status": "blocked", "reason": "session_id and data are required"}
        session_id = self._terminal_session_id(params)
        if isinstance(session_id, dict):
            return session_id
        raw = params["data"]
        if not isinstance(raw, str):
            return {"status": "blocked", "reason": "data must be base64"}
        try:
            pane = self._pane(params)
            if pane is None:
                raise ValueError("pane must be a pane id")
            data = base64.b64decode(raw, validate=True)
            written = self._control_plane.terminal_write(session_id, data, pane)
        except (binascii.Error, ValueError) as error:
            return {"status": "blocked", "reason": str(error) or "data must be base64"}
        return {"status": "ready", "written": written}

    def _terminal_resize(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) - {"pane"} != {"session_id", "cols", "rows"}:
            return {"status": "blocked", "reason": "session_id, cols and rows are required"}
        session_id = self._terminal_session_id(params)
        if isinstance(session_id, dict):
            return session_id
        cols, rows = params["cols"], params["rows"]
        if not isinstance(cols, int) or not isinstance(rows, int) or isinstance(cols, bool) or isinstance(rows, bool):
            return {"status": "blocked", "reason": "cols and rows must be integers"}
        pane = self._pane(params)
        if pane is None:
            return {"status": "blocked", "reason": "pane must be a pane id"}
        try:
            self._control_plane.terminal_resize(session_id, cols, rows, pane)
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}
        return {"status": "ready"}

    def _isolation_options(self, params: Mapping[str, object]) -> dict[str, object]:
        """Where this agent can run right now; unavailable modes say why."""
        if set(params) != {"profile_id"}:
            return {"status": "blocked", "reason": "profile_id is required"}
        raw = params["profile_id"]
        try:
            profile_id = UUID(raw) if isinstance(raw, str) else None
        except ValueError:
            profile_id = None
        if profile_id is None:
            return {"status": "blocked", "reason": "profile_id must be a UUID"}
        loaded = self._store.get_agent_profile(profile_id)
        if not loaded.available:
            return {"status": "unavailable", "reason": loaded.reason or "control store unavailable"}
        if loaded.profile is None:
            return {"status": "blocked", "reason": "agent profile not found"}
        docker = docker_option(loaded.profile.display_name)
        sbx = sbx_option(loaded.profile.display_name)
        return {
            "status": "ready",
            "options": [
                {"mode": "trusted_host", "available": True, "reason": None, "fix": None,
                 "can_start_runtime": False, "fallback_mode": None, "modes": []},
                docker.document(),
                sbx.document(),
            ],
        }

    @staticmethod
    def _container_runtime() -> dict[str, object]:
        report = resolve_container_runtime()
        return {
            "status": "ready",
            "available": report.available,
            "kind": report.kind.value if report.kind is not None else None,
            "version": report.server_version,
            "issues": list(report.issues),
            "startable": startable_runtime(),
        }

    @staticmethod
    def _runtime_start() -> dict[str, object]:
        started = start_runtime()
        if started is None:
            return {"status": "blocked", "reason": "neither OrbStack nor Docker Desktop is installed"}
        return {"status": "ready", "started": started}

    def _session_add_agent(self, params: Mapping[str, object]) -> dict[str, object]:
        required = {"session_id", "profile_id", "trusted_host_confirmation"}
        if not required.issubset(params) or set(params) - required - {"prompt", "cols", "rows"}:
            return {"status": "blocked", "reason": "session_id, profile_id and trusted_host_confirmation are required"}
        session_id = self._terminal_session_id(params)
        if isinstance(session_id, dict):
            return session_id
        raw_profile, prompt = params["profile_id"], params.get("prompt", "")
        confirmation = params["trusted_host_confirmation"]
        cols, rows = params.get("cols", 100), params.get("rows", 30)
        if not isinstance(raw_profile, str) or not isinstance(prompt, str) or not isinstance(confirmation, bool):
            return {"status": "blocked", "reason": "invalid agent request"}
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in (cols, rows)):
            return {"status": "blocked", "reason": "cols and rows must be integers"}
        try:
            profile_id = UUID(raw_profile)
            joined = self._control_plane.add_agent(
                session_id, profile_id, prompt=prompt, cols=cols, rows=rows,
                trusted_host_confirmation=confirmation,
            )
        except ControlPlaneUnavailable as error:
            return {"status": "unavailable", "reason": str(error)}
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}
        document: dict[str, object] = {"status": joined.status}
        if joined.reason:
            document["reason"] = joined.reason
        if joined.pane is not None:
            document["pane"] = joined.pane
        if joined.decision is not None:
            document["decision"] = self._decision_document(joined.decision)
        return document

    def _session_close_agent(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) != {"session_id", "pane"}:
            return {"status": "blocked", "reason": "session_id and pane are required"}
        session_id = self._terminal_session_id(params)
        if isinstance(session_id, dict):
            return session_id
        pane = self._pane(params)
        if pane is None:
            return {"status": "blocked", "reason": "pane must be a pane id"}
        try:
            self._control_plane.close_agent(session_id, pane)
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}
        return {"status": "ready"}

    def _session_stage_close(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) != {"session_id", "pane"}:
            return {"status": "blocked", "reason": "session_id and pane are required"}
        session_id = self._terminal_session_id(params)
        if isinstance(session_id, dict):
            return session_id
        pane = self._pane(params)
        if pane is None:
            return {"status": "blocked", "reason": "pane must be a pane id"}
        try:
            self._control_plane.close_stage(session_id, pane)
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}
        return {"status": "ready"}

    def _session_launch_pipeline(self, params: Mapping[str, object]) -> dict[str, object]:
        self._ensure_store_initialized()
        required = {"repository", "stages", "objective", "trusted_host_confirmation"}
        optional = {"interactive", "cols", "rows", "custom_needs"}
        if not required.issubset(params) or set(params) - required - optional:
            return {
                "status": "blocked",
                "reason": "repository, stages, objective, and trusted_host_confirmation are required",
            }
        repository = params["repository"]
        raw_stages = params["stages"]
        objective = params["objective"]
        confirmation = params["trusted_host_confirmation"]
        interactive = params.get("interactive", False)
        cols, rows = params.get("cols", 120), params.get("rows", 32)
        if not isinstance(repository, str) or not isinstance(objective, str):
            return {"status": "blocked", "reason": "repository and objective must be strings"}
        if not isinstance(confirmation, bool) or not isinstance(interactive, bool):
            return {"status": "blocked", "reason": "confirmation and interactive must be boolean"}
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in (cols, rows)):
            return {"status": "blocked", "reason": "cols and rows must be integers"}
        if not isinstance(raw_stages, list) or not raw_stages:
            return {"status": "blocked", "reason": "stages must be a non-empty list"}

        stages: list[StageSpec] = []
        for item in raw_stages:
            if not isinstance(item, Mapping) or not isinstance(item.get("profile_id"), str):
                return {"status": "blocked", "reason": "each stage requires profile_id"}
            try:
                pid = UUID(item["profile_id"])
            except ValueError:
                return {"status": "blocked", "reason": "stage profile_id must be a UUID"}
            stage_prompt = item.get("prompt", "")
            stage_inter = item.get("interactive", interactive)
            stage_name = item.get("name")
            if not isinstance(stage_prompt, str) or not isinstance(stage_inter, bool):
                return {"status": "blocked", "reason": "invalid stage fields"}
            stages.append(
                StageSpec(
                    profile_id=pid,
                    prompt=stage_prompt,
                    interactive=stage_inter,
                    name=stage_name if isinstance(stage_name, str) else None,
                )
            )
        try:
            custom_needs = self._parse_custom_needs(
                params.get("custom_needs"), preset_fallback="stage_pipeline"
            )
            launched = self._control_plane.launch_pipeline(
                Path(repository),
                stages,
                objective=objective,
                trusted_host_confirmation=confirmation,
                interactive=interactive,
                cols=cols,
                rows=rows,
                timeout_seconds=(8 * 3600.0 if interactive else 1800.0),
                custom_needs=custom_needs,
            )
        except ControlPlaneUnavailable as error:
            return {"status": "unavailable", "reason": str(error)}
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}

        document: dict[str, object] = {"status": launched.status}
        if launched.reason:
            document["reason"] = launched.reason
        if launched.session is not None:
            document["session"] = self._session_document(launched.session)
        if launched.decision is not None:
            document["decision"] = self._decision_document(launched.decision)
        return document

    def _session_memory(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) != {"session_id"}:
            return {"status": "blocked", "reason": "session_id is required"}
        session_id = self._terminal_session_id(params)
        if isinstance(session_id, dict):
            return session_id
        try:
            memory = self._control_plane.get_session_memory(session_id)
        except ControlPlaneUnavailable as error:
            return {"status": "unavailable", "reason": str(error)}
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}
        return {"status": "ready", "memory": memory}

    def _policy_evaluate(self, params: Mapping[str, object]) -> dict[str, object]:
        if "prompt" not in params or set(params) - {
            "prompt",
            "preset",
            "focus_profile_id",
            "focus_harness_name",
            "allow_hosts",
        }:
            return {"status": "blocked", "reason": "prompt is required"}
        prompt = params["prompt"]
        if not isinstance(prompt, str):
            return {"status": "blocked", "reason": "prompt must be a string"}
        preset_str = str(params.get("preset", "auto_route"))
        if preset_str not in {e.value for e in ExecutionPreset}:
            return {"status": "blocked", "reason": "invalid preset"}
        raw_focus_id = params.get("focus_profile_id")
        raw_focus_name = params.get("focus_harness_name")
        allow_hosts = params.get("allow_hosts", ())
        if not isinstance(allow_hosts, (list, tuple)) or any(
            not isinstance(h, str) for h in allow_hosts
        ):
            return {"status": "blocked", "reason": "allow_hosts must be a list of strings"}
        try:
            custom_needs = CustomPolicyNeeds(
                preset=ExecutionPreset(preset_str),
                focus_profile_id=UUID(raw_focus_id) if isinstance(raw_focus_id, str) else None,
                focus_harness_name=raw_focus_name if isinstance(raw_focus_name, str) else None,
                allow_hosts=tuple(h.strip() for h in allow_hosts if h.strip()),
            )
            assessment = classify_prompt_requirements(prompt, custom_needs=custom_needs)
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}

        loaded = self._store.list_agent_profiles()
        profiles = list(loaded.profiles) if loaded.available else []
        candidates = tuple(
            RouterCandidate(
                id=str(p.id),
                name=p.display_name,
                readiness=p.readiness.value,
            )
            for p in profiles
        )
        rec_profile_id: str | None = None
        rec_harness: str | None = None
        rationale = assessment.rationale
        agent_profile: AgentCliProfile | None = None
        try:
            router_dec = recommend_profile_for_prompt(
                prompt,
                candidates,
                work_kind=assessment.work_kind,
                focus_profile_id=str(custom_needs.focus_profile_id)
                if custom_needs.focus_profile_id
                else None,
                focus_harness_name=custom_needs.focus_harness_name,
            )
            rec_profile_id = router_dec.recommended_profile_id
            agent_profile = next(
                (p for p in profiles if str(p.id) == rec_profile_id), None
            )
            rec_harness = agent_profile.display_name if agent_profile else None
            rationale = f"{router_dec.rationale} {assessment.rationale}"
        except RouterUnavailable:
            pass

        decision = decide_with_preset(
            ExecutionPreset(preset_str),
            assessment.requirements,
            agent_profile=agent_profile,
            launch_acknowledged=True,
            custom_needs=custom_needs,
        )
        return {
            "status": "ready",
            "work_kind": assessment.work_kind.value,
            "suggested_preset": assessment.suggested_preset.value,
            "suggested_hosts": list(assessment.suggested_hosts),
            "recommended_profile_id": rec_profile_id,
            "recommended_harness": rec_harness,
            "recommended_isolation": decision.isolation_mode.value,
            "rationale": rationale,
            "decision": self._decision_document(decision),
        }

    def _session_panes(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) != {"session_id"}:
            return {"status": "blocked", "reason": "session_id is required"}
        session_id = self._terminal_session_id(params)
        if isinstance(session_id, dict):
            return session_id
        try:
            panes = self._control_plane.session_panes(session_id)
        except ControlPlaneUnavailable as error:
            return {"status": "unavailable", "reason": str(error)}
        except ValueError as error:
            return {"status": "blocked", "reason": str(error)}
        return {"status": "ready", "panes": panes}

    def _session_evidence(self, params: Mapping[str, object]) -> dict[str, object]:
        """Read-only view of a session's git binding and changed paths.

        Only the session's own evidence files are read, each bounded; a missing
        or malformed file is reported as ``null`` rather than guessed at.
        """
        if set(params) != {"session_id"}:
            return {"status": "blocked", "reason": "session_id is required"}
        raw_session_id = params["session_id"]
        if not isinstance(raw_session_id, str):
            return {"status": "blocked", "reason": "session_id must be a UUID"}
        try:
            session_id = UUID(raw_session_id)
            sessions = self._control_plane.list_sessions()
        except ControlPlaneUnavailable as error:
            return {"status": "unavailable", "reason": str(error)}
        except ValueError:
            return {"status": "blocked", "reason": "session_id must be a UUID"}
        session = next((item for item in sessions if item.id == session_id), None)
        if session is None:
            return {"status": "blocked", "reason": "managed session not found"}

        try:
            self._control_plane.get_session_memory(session_id)
        except Exception:
            pass

        directory = Path(session.evidence_directory)
        git_context = _read_bounded_json(directory / "git_context.json")
        if isinstance(git_context, dict):
            git_context = {
                key: git_context.get(key)
                for key in _GIT_CONTEXT_FIELDS
                if isinstance(git_context.get(key), (str, bool))
            }
        else:
            git_context = None

        memory_doc = _read_bounded_json(directory / "session_memory.json")
        changes_document = _read_bounded_json(directory / "changes.json")
        if not isinstance(changes_document, dict) and isinstance(memory_doc, dict):
            cum_diff = memory_doc.get("cumulative_diff")
            if isinstance(cum_diff, dict):
                changes_document = cum_diff
        changes: dict[str, object] | None = None
        if isinstance(changes_document, dict):
            changes = {"truncated": False}
            for kind in ("added", "removed", "modified"):
                paths = [
                    item[:_MAX_EVIDENCE_PATH]
                    for item in changes_document.get(kind, [])
                    if isinstance(item, str)
                ] if isinstance(changes_document.get(kind), list) else []
                if len(paths) > _MAX_EVIDENCE_PATHS:
                    changes["truncated"] = True
                changes[kind] = paths[:_MAX_EVIDENCE_PATHS]
        source_document = _read_bounded_json(directory / "source_changes.json")
        source_changes: list[str] | None = None
        if isinstance(source_document, dict) and isinstance(
            source_document.get("meaningful"), list
        ):
            source_changes = [
                item[:_MAX_EVIDENCE_PATH]
                for item in source_document["meaningful"]
                if isinstance(item, str)
            ][:_MAX_EVIDENCE_PATHS]
        integrity = verify_evidence(directory) if (directory / "events.jsonl").exists() else None
        merkle_root = (
            memory_doc.get("merkle_root")
            if isinstance(memory_doc, dict) and isinstance(memory_doc.get("merkle_root"), str)
            else None
        )
        err_prov = memory_doc.get("error_provenance") if isinstance(memory_doc, dict) else None
        has_error = (
            bool(err_prov.get("has_error"))
            if isinstance(err_prov, dict)
            else None
        )
        return {
            "status": "ready",
            "session_id": str(session_id),
            "git_context": git_context,
            "changes": changes,
            "source_changes": source_changes,
            "terminal": (directory / "terminal.json").exists(),
            "merkle_root": merkle_root,
            "has_error": has_error,
            "integrity": None if integrity is None else {
                "valid": integrity["valid"],
                "events": integrity["events"],
                "head": integrity["head"],
                "problems": list(integrity["problems"])[:5],
            },
        }

    def _read_session_output(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) != {"session_id", "cursor"}:
            return {
                "status": "blocked",
                "reason": "session_id and cursor are required",
            }
        raw_session_id = params["session_id"]
        raw_cursor = params["cursor"]
        if not isinstance(raw_session_id, str):
            return {"status": "blocked", "reason": "session_id must be a UUID"}
        if not isinstance(raw_cursor, Mapping) or set(raw_cursor) != {"stdout", "stderr"}:
            return {
                "status": "blocked",
                "reason": "cursor must contain stdout and stderr offsets",
            }
        try:
            session_id = UUID(raw_session_id)
            cursor = OutputCursor(
                stdout=raw_cursor["stdout"],
                stderr=raw_cursor["stderr"],
            )
            cursor.validate()
            page = self._control_plane.read_session_output(session_id, cursor)
            page.validate()
            if page.session_id != session_id:
                raise ValueError("session output belongs to another session")
        except ControlPlaneUnavailable as error:
            return {"status": "unavailable", "reason": str(error)}
        except (ValueError, TypeError) as error:
            return {"status": "blocked", "reason": str(error)}
        return {"status": "ready", **self._output_page_document(page)}

    @staticmethod
    def _output_page_document(page: OutputPage) -> dict[str, object]:
        return {
            "session_id": str(page.session_id),
            "stdout": page.stdout,
            "stderr": page.stderr,
            "cursor": {
                "stdout": page.cursor.stdout,
                "stderr": page.cursor.stderr,
            },
            "complete": page.complete,
            "output_truncated": page.output_truncated,
        }

    def _session_cancel(self, params: Mapping[str, object]) -> dict[str, object]:
        if set(params) != {"session_id", "reason"}:
            return {
                "status": "blocked",
                "reason": "session_id and reason are required",
            }
        raw_session_id = params["session_id"]
        reason = params["reason"]
        if not isinstance(raw_session_id, str):
            return {"status": "blocked", "reason": "session_id must be a UUID"}
        if not isinstance(reason, str):
            return {"status": "blocked", "reason": "reason must be a string"}
        try:
            session_id = UUID(raw_session_id)
            cancelled = self._control_plane.cancel_session(session_id, reason)
        except ControlPlaneUnavailable as error:
            return {"status": "unavailable", "reason": str(error)}
        except (ValueError, TypeError) as error:
            return {"status": "blocked", "reason": str(error)}
        return {"status": "ready", "session": self._session_document(cancelled)}

    def _session_delete(self, params: Mapping[str, object]) -> dict[str, object]:
        self._ensure_store_initialized()
        if set(params) != {"session_id"}:
            return {"status": "blocked", "reason": "session_id is required"}
        raw_session_id = params["session_id"]
        if not isinstance(raw_session_id, str):
            return {"status": "blocked", "reason": "session_id must be a UUID"}
        try:
            session_id = UUID(raw_session_id)
            deleted = self._control_plane.delete_session(session_id)
        except ControlPlaneUnavailable as error:
            return {"status": "unavailable", "reason": str(error)}
        except (ValueError, TypeError) as error:
            return {"status": "blocked", "reason": str(error)}
        return {"status": "ready", "session_id": str(deleted.id)}

    def _overview(self) -> dict[str, object]:
        self._ensure_store_initialized()
        health = self._store.health()
        if self._startup_reason or not health.available:
            return {
                "status": "unavailable",
                "reason": self._startup_reason or health.reason or "control store unavailable",
            }

        sessions = self._store.list_managed_sessions()
        approvals = self._store.list_pending_approvals(now=datetime.now(timezone.utc))
        extensions = self._extension_listing()
        if (
            not sessions.available
            or not approvals.available
            or (extensions is not None and not extensions.available)
        ):
            return {
                "status": "unavailable",
                "reason": (
                    sessions.reason
                    or approvals.reason
                    or (extensions.reason if extensions is not None else None)
                    or "control store unavailable"
                ),
            }
        active_states = {
            ManagedSessionState.QUEUED,
            ManagedSessionState.RUNNING,
            ManagedSessionState.APPROVAL_PENDING,
        }
        active_sessions = sum(
            session.state in active_states for session in sessions.sessions
        )
        backend = self._control_plane.host_backend()
        return {
            "status": "ready",
            "active_sessions": active_sessions,
            "max_sessions": MAX_ACTIVE_SESSIONS,
            "pending_approvals": len(approvals.requests),
            "extensions": len(extensions.extensions) if extensions is not None else 0,
            "host_backend": self._host_backend_document(backend),
        }

    @staticmethod
    def _host_backend_document(backend: HostBackendReport) -> dict[str, object]:
        return {
            "mode": backend.mode.value if backend.mode is not None else None,
            "host_system": backend.host_system,
            "architecture": backend.architecture,
            "ready": backend.ready,
            "issues": list(backend.issues),
        }

    def _stats(self) -> dict[str, object]:
        self._ensure_store_initialized()
        health = self._store.health()
        if self._startup_reason or not health.available:
            return {
                "status": "unavailable",
                "reason": self._startup_reason or health.reason or "control store unavailable",
            }

        sessions = self._store.list_managed_sessions()
        approvals = self._store.list_pending_approvals(now=datetime.now(timezone.utc))
        extensions = self._extension_listing()
        if (
            not sessions.available
            or not approvals.available
            or (extensions is not None and not extensions.available)
        ):
            return {
                "status": "unavailable",
                "reason": (
                    sessions.reason
                    or approvals.reason
                    or (extensions.reason if extensions is not None else None)
                    or "control store unavailable"
                ),
            }
        counts: dict[str, int] = {}
        for session in sessions.sessions:
            counts[session.state.value] = counts.get(session.state.value, 0) + 1
        active_states = {
            ManagedSessionState.QUEUED,
            ManagedSessionState.RUNNING,
            ManagedSessionState.APPROVAL_PENDING,
        }
        backend = self._control_plane.host_backend()
        return {
            "status": "ready",
            "active_sessions": sum(
                session.state in active_states for session in sessions.sessions
            ),
            "max_sessions": MAX_ACTIVE_SESSIONS,
            "pending_approvals": len(approvals.requests),
            "extensions": len(extensions.extensions) if extensions is not None else 0,
            "sessions": counts,
            "host_backend": self._host_backend_document(backend),
            "mcp": self._mcp_servers(),
            "tokens": {"out": None, "in": None},
        }

    def _extension_listing(self) -> ExtensionListResult | None:
        list_extensions = getattr(self._store, "list_extensions", None)
        if not callable(list_extensions):
            return None
        return list_extensions()

    def _mcp_servers(self, home: Path | None = None) -> dict[str, object]:
        """Configured MCP servers per agent CLI, from local config files only.

        Odessus does not launch MCP servers, so this reports what is
        *configured* for each CLI, never "connected". Unreadable or missing
        configs count as zero; parse failures are listed in "issues".
        """
        base = home or Path.home()
        issues: list[str] = []
        counts: dict[str, int] = {}
        for name, factory in _MCP_CONFIG_FACTORIES:
            path = factory(base)
            count, issue = _count_mcp_servers(name, path)
            counts[name] = count
            if issue is not None:
                issues.append(issue)
        return {"servers": counts, "issues": issues}

    @staticmethod
    def _error(
        request_id: object,
        code: str,
        message: str,
    ) -> dict[str, object]:
        return {
            "version": PROTOCOL_VERSION,
            "id": request_id if isinstance(request_id, str) else None,
            "ok": False,
            "error": {"code": code, "message": message},
        }

    @staticmethod
    def _encoded_size(value: object) -> int:
        return len(json.dumps(value, separators=(",", ":")).encode("utf-8"))


def default_store() -> ControlStore:
    return ControlStore(
        socket_directory=DEFAULT_SOCKET_DIRECTORY,
        database=DEFAULT_DATABASE,
    )


def serve_stdio(
    *,
    store: _Store | None = None,
    input_stream: IO[str] | None = None,
    output_stream: IO[str] | None = None,
) -> int:
    """Serve bounded request/response lines until EOF."""
    input_stream = input_stream or sys.stdin
    output_stream = output_stream or sys.stdout
    selected_store = store or default_store()
    startup_reason: str | None = None
    try:
        schema = selected_store.initialize()
        if not schema.available:
            startup_reason = schema.reason or "control-store schema is unavailable"
    except Exception:
        startup_reason = "control-store schema is unavailable"

    adapter = StdioAdapter(selected_store, startup_reason=startup_reason)
    try:
        for line in input_stream:
            response = adapter.handle_line(line.rstrip("\r\n"))
            output_stream.write(json.dumps(response, separators=(",", ":")) + "\n")
            output_stream.flush()
    finally:
        adapter.close()
    return 0
