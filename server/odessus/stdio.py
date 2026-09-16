from __future__ import annotations

import json
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Callable, Mapping, Protocol
from uuid import UUID

from odessus.control_plane import (
    ControlPlane,
    ControlPlaneUnavailable,
    LaunchRequest,
)
from odessus.host_capabilities import HostBackendReport
from odessus.control_store import (
    AgentCliProfileResult,
    ApprovalRequestListResult,
    ControlStore,
    ControlStoreHealth,
    ManagedSessionListResult,
)
from odessus.models import (
    AgentCliProfile,
    ExecutionMode,
    IsolationMode,
    ManagedSession,
    ManagedSessionState,
    NetworkAccess,
    OutputCursor,
    OutputPage,
    PolicyDecision,
    TaskRequirements,
)
from odessus.profiles import ProfileService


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

    def save_agent_profile(self, profile: AgentCliProfile) -> AgentCliProfileResult: ...

    def list_managed_sessions(self) -> ManagedSessionListResult: ...

    def list_pending_approvals(self, *, now: datetime) -> ApprovalRequestListResult: ...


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
        if method in {"ping", "health", "overview", "profiles", "stats"} and params:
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
            elif method == "profiles":
                result = self._profiles_document()
            elif method == "profile_probe":
                result = self._profile_probe(params)
            elif method == "profile_connect":
                result = self._profile_connect(params)
            elif method == "sessions":
                result = self._sessions_document()
            elif method == "session_launch":
                result = self._session_launch(params)
            elif method == "session_cancel":
                result = self._session_cancel(params)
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

    def _health(self) -> dict[str, object]:
        health = self._store.health()
        return {
            "status": "ready" if health.available and not self._startup_reason else "unavailable",
            "database": health.database,
            "vector_version": health.vector_version,
            "reason": self._startup_reason or health.reason,
        }

    def _profiles_document(self) -> dict[str, object]:
        discovered = self._profiles.discover()
        profiles: list[dict[str, object]] = []
        for item in discovered:
            draft = self._profiles.draft(item)
            stored = self._store.get_agent_profile(draft.id)
            profile = stored.profile if stored.available and stored.profile else draft
            profiles.append(self._profile_document(profile))
        return {"status": "ready", "profiles": profiles}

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

        stored = self._store.get_agent_profile(profile_id)
        if not stored.available:
            return {
                "status": "unavailable",
                "reason": stored.reason or "control store unavailable",
            }
        if stored.profile is not None:
            return stored.profile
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
        return {
            "id": str(profile.id),
            "name": profile.display_name,
            "executable": str(profile.executable),
            "readiness": profile.readiness.value,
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

    def _session_launch(self, params: Mapping[str, object]) -> dict[str, object]:
        required = {"profile_id", "repository", "prompt", "trusted_host_confirmation"}
        if set(params) != required:
            return {
                "status": "blocked",
                "reason": "profile_id, repository, prompt, and trusted_host_confirmation are required",
            }
        raw_profile_id = params["profile_id"]
        repository = params["repository"]
        prompt = params["prompt"]
        confirmation = params["trusted_host_confirmation"]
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
        except ValueError:
            return {"status": "blocked", "reason": "profile_id must be a UUID"}

        try:
            launched = self._control_plane.launch_session(
                LaunchRequest(
                    profile_id=profile_id,
                    repository=Path(repository),
                    prompt=prompt,
                    requirements=TaskRequirements(
                        network=NetworkAccess.HOST_DEFAULT,
                        agent_cli=True,
                    ),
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

    def _overview(self) -> dict[str, object]:
        health = self._store.health()
        if self._startup_reason or not health.available:
            return {
                "status": "unavailable",
                "reason": self._startup_reason or health.reason or "control store unavailable",
            }

        sessions = self._store.list_managed_sessions()
        approvals = self._store.list_pending_approvals(now=datetime.now(timezone.utc))
        if not sessions.available or not approvals.available:
            return {
                "status": "unavailable",
                "reason": sessions.reason or approvals.reason or "control store unavailable",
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
        health = self._store.health()
        if self._startup_reason or not health.available:
            return {
                "status": "unavailable",
                "reason": self._startup_reason or health.reason or "control store unavailable",
            }

        sessions = self._store.list_managed_sessions()
        approvals = self._store.list_pending_approvals(now=datetime.now(timezone.utc))
        if not sessions.available or not approvals.available:
            return {
                "status": "unavailable",
                "reason": sessions.reason or approvals.reason or "control store unavailable",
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
            "sessions": counts,
            "host_backend": self._host_backend_document(backend),
            "mcp": self._mcp_servers(),
            "tokens": {"out": None, "in": None},
        }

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
