from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Mapping, Protocol
from uuid import UUID

import psycopg

from odessus.extensions import ExtensionManifest
from odessus.models import (
    AgentCliProfile,
    AgentProfileReadiness,
    ApprovalGrant,
    ApprovalRequest,
    ApprovalStatus,
    Capability,
    ExecutionMode,
    IsolationMode,
    ManagedSession,
    ManagedSessionState,
)


class _Cursor(Protocol):
    def __enter__(self) -> _Cursor: ...

    def __exit__(self, exc_type, exc, traceback) -> bool: ...

    def execute(
        self,
        query: str,
        parameters: tuple[object, ...] | None = None,
    ) -> None: ...

    def fetchone(self) -> tuple[object, ...] | None: ...

    def fetchall(self) -> list[tuple[object, ...]]: ...


class _Connection(Protocol):
    def __enter__(self) -> _Connection: ...

    def __exit__(self, exc_type, exc, traceback) -> bool: ...

    def cursor(self) -> _Cursor: ...


Connect = Callable[..., _Connection]


_MIGRATIONS: tuple[tuple[int, str | None], ...] = (
    (1, None),
    (
        2,
        "CREATE TABLE IF NOT EXISTS odessus_agent_cli_profiles ("
        "id uuid PRIMARY KEY, "
        "display_name text NOT NULL CHECK (btrim(display_name) <> ''), "
        "executable text NOT NULL CHECK (left(executable, 1) = '/'), "
        "version_argv jsonb NOT NULL CHECK (jsonb_typeof(version_argv) = 'array'), "
        "launch_argv_template jsonb NOT NULL "
        "CHECK (jsonb_typeof(launch_argv_template) = 'array'), "
        "readiness text NOT NULL CHECK (readiness IN "
        "('detected', 'executable_ready', 'connected', 'unavailable')), "
        "created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP, "
        "updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP"
        ")",
    ),
    (
        3,
        "CREATE TABLE IF NOT EXISTS odessus_managed_sessions ("
        "id uuid PRIMARY KEY, "
        "profile_id uuid NOT NULL REFERENCES odessus_agent_cli_profiles(id), "
        "repository text NOT NULL CHECK (left(repository, 1) = '/'), "
        "workspace text NOT NULL CHECK (left(workspace, 1) = '/'), "
        "prompt_digest char(64) NOT NULL "
        "CHECK (prompt_digest ~ '^[0-9a-f]{64}$'), "
        "execution_mode text NOT NULL CHECK (execution_mode IN "
        "('isolated', 'trusted_host')), "
        "isolation_mode text NOT NULL CHECK (isolation_mode IN "
        "('wasmtime', 'docker', 'firecracker', 'apple_virtualization', "
        "'hyperv', 'wsl2', 'trusted_host')), "
        "state text NOT NULL CHECK (state IN "
        "('queued', 'running', 'approval_pending', 'completed', 'failed', "
        "'cancelled', 'expired')), "
        "process_id integer CHECK (process_id > 0), "
        "evidence_directory text NOT NULL CHECK (left(evidence_directory, 1) = '/'), "
        "started_at timestamptz, "
        "finished_at timestamptz, "
        "created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP, "
        "updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP"
        ")",
    ),
    (
        4,
        "CREATE TABLE IF NOT EXISTS odessus_capability_requests ("
        "id uuid PRIMARY KEY, "
        "session_id uuid NOT NULL REFERENCES odessus_managed_sessions(id), "
        "capability text NOT NULL CHECK (capability IN "
        "('workspace_write', 'package_install', 'network', 'secret', 'subprocess')), "
        "scope jsonb NOT NULL CHECK (jsonb_typeof(scope) = 'object' AND scope <> '{}'::jsonb), "
        "justification text NOT NULL CHECK (char_length(btrim(justification)) BETWEEN 1 AND 1000), "
        "requested_at timestamptz NOT NULL, "
        "expires_at timestamptz NOT NULL CHECK ("
        "expires_at > requested_at AND expires_at <= requested_at + INTERVAL '5 minutes'), "
        "status text NOT NULL CHECK (status IN ('pending', 'approved', 'denied', 'expired')), "
        "created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP, "
        "updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP"
        ")",
    ),
    (
        5,
        "CREATE TABLE IF NOT EXISTS odessus_approval_grants ("
        "id uuid PRIMARY KEY, "
        "request_id uuid NOT NULL UNIQUE REFERENCES odessus_capability_requests(id), "
        "session_id uuid NOT NULL REFERENCES odessus_managed_sessions(id), "
        "scope jsonb NOT NULL CHECK (jsonb_typeof(scope) = 'object' AND scope <> '{}'::jsonb), "
        "one_use boolean NOT NULL CHECK (one_use), "
        "expires_at timestamptz NOT NULL, "
        "decision_at timestamptz NOT NULL CHECK (expires_at > decision_at), "
        "approved_by text NOT NULL CHECK (approved_by = 'local_operator'), "
        "created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP"
        ")",
    ),
    (
        6,
        "ALTER TABLE odessus_capability_requests "
        "ADD COLUMN IF NOT EXISTS decision_reason text "
        "CHECK (decision_reason IS NULL OR "
        "char_length(btrim(decision_reason)) BETWEEN 1 AND 500)",
    ),
    (
        7,
        "ALTER TABLE odessus_managed_sessions "
        "DROP CONSTRAINT IF EXISTS odessus_managed_sessions_isolation_mode_check, "
        "ADD CONSTRAINT odessus_managed_sessions_isolation_mode_check "
        "CHECK (isolation_mode IN ('wasmtime', 'docker', 'firecracker', "
        "'apple_virtualization', 'trusted_host'))",
    ),
    (
        8,
        "ALTER TABLE odessus_managed_sessions "
        "DROP CONSTRAINT IF EXISTS odessus_managed_sessions_isolation_mode_check, "
        "ADD CONSTRAINT odessus_managed_sessions_isolation_mode_check "
        "CHECK (isolation_mode IN ('wasmtime', 'docker', 'firecracker', "
        "'apple_virtualization', 'hyperv', 'wsl2', 'trusted_host'))",
    ),
    (
        9,
        "CREATE TABLE IF NOT EXISTS odessus_extensions ("
        "id uuid PRIMARY KEY, "
        "name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 200), "
        "version text NOT NULL CHECK (char_length(btrim(version)) BETWEEN 1 AND 100), "
        "source_path text NOT NULL CHECK (left(source_path, 1) = '/'), "
        "kind text NOT NULL CHECK (kind IN ('skill', 'mcp')), "
        "content_digest char(64) NOT NULL CHECK (content_digest ~ '^[0-9a-f]{64}$'), "
        "compatible_profile_kinds jsonb NOT NULL CHECK ("
        "jsonb_typeof(compatible_profile_kinds) = 'array' AND "
        "jsonb_array_length(compatible_profile_kinds) > 0), "
        "status text NOT NULL CHECK (status IN ('registered', 'unsupported', 'applied', 'failed')), "
        "created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP, "
        "updated_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP"
        ")",
    ),
    (
        10,
        "ALTER TABLE odessus_managed_sessions "
        "DROP CONSTRAINT IF EXISTS odessus_managed_sessions_isolation_mode_check, "
        "ADD CONSTRAINT odessus_managed_sessions_isolation_mode_check "
        "CHECK (isolation_mode IN ('wasmtime', 'docker', 'docker_sandbox', 'firecracker', "
        "'apple_virtualization', 'hyperv', 'wsl2', 'trusted_host'))",
    ),
)


@dataclass(frozen=True, slots=True)
class ControlStoreHealth:
    available: bool
    database: str
    vector_version: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ControlStoreSchema:
    available: bool
    version: int | None = None
    applied_versions: tuple[int, ...] = ()
    initial_migration_applied: bool = False
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class AgentCliProfileResult:
    available: bool
    profile: AgentCliProfile | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class AgentCliProfileListResult:
    available: bool
    profiles: tuple[AgentCliProfile, ...] = ()
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ExtensionResult:
    available: bool
    extension: ExtensionManifest | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ExtensionListResult:
    available: bool
    extensions: tuple[ExtensionManifest, ...] = ()
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ManagedSessionResult:
    available: bool
    session: ManagedSession | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ManagedSessionListResult:
    available: bool
    sessions: tuple[ManagedSession, ...] = ()
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ApprovalRequestResult:
    available: bool
    request: ApprovalRequest | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ApprovalRequestListResult:
    available: bool
    requests: tuple[ApprovalRequest, ...] = ()
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ApprovalGrantResult:
    available: bool
    grant: ApprovalGrant | None = None
    reason: str | None = None


class ControlStore:
    """PostgreSQL/pgvector health boundary for the local control plane."""

    def __init__(
        self,
        *,
        socket_directory: Path,
        database: str,
        connect: Connect | None = None,
    ) -> None:
        if not socket_directory.is_absolute():
            raise ValueError("socket_directory must be absolute")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database):
            raise ValueError("database must be a PostgreSQL identifier")

        self.socket_directory = socket_directory
        self.database = database
        self._connect = connect or psycopg.connect

    def health(self) -> ControlStoreHealth:
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT extversion FROM pg_extension "
                        "WHERE extname = 'vector'"
                    )
                    row = cursor.fetchone()
        except Exception:
            return ControlStoreHealth(
                available=False,
                database=self.database,
                reason="PostgreSQL control store is unavailable",
            )

        if row is None:
            return ControlStoreHealth(
                available=False,
                database=self.database,
                reason="pgvector extension is missing",
            )

        return ControlStoreHealth(
            available=True,
            database=self.database,
            vector_version=row[0],
        )

    def initialize(self) -> ControlStoreSchema:
        """Apply all idempotent migrations and report the current schema version."""
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT extversion FROM pg_extension "
                        "WHERE extname = 'vector'"
                    )
                    if cursor.fetchone() is None:
                        return ControlStoreSchema(
                            available=False,
                            reason="pgvector extension is missing",
                        )
                    cursor.execute(
                        "CREATE TABLE IF NOT EXISTS odessus_schema_migrations ("
                        "version integer PRIMARY KEY CHECK (version > 0), "
                        "applied_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP"
                        ")"
                    )
                    cursor.execute("SELECT pg_advisory_xact_lock(839104116)")
                    cursor.execute("SELECT version FROM odessus_schema_migrations")
                    existing_versions = {int(r[0]) for r in cursor.fetchall()}

                    applied_versions: list[int] = []
                    for version, statement in _MIGRATIONS:
                        if version in existing_versions:
                            continue
                        if statement:
                            cursor.execute(statement)
                        cursor.execute(
                            "INSERT INTO odessus_schema_migrations (version) "
                            f"VALUES ({version}) ON CONFLICT (version) DO NOTHING "
                            "RETURNING version"
                        )
                        if cursor.fetchone() is not None:
                            applied_versions.append(version)

                    cursor.execute(
                        "SELECT MAX(version) FROM odessus_schema_migrations"
                    )
                    row = cursor.fetchone()
        except Exception:
            return ControlStoreSchema(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        if row is None or row[0] is None:
            return ControlStoreSchema(
                available=False,
                reason="control-store schema version is missing",
            )

        return ControlStoreSchema(
            available=True,
            version=int(row[0]),
            applied_versions=tuple(applied_versions),
            initial_migration_applied=1 in applied_versions,
        )

    def save_agent_profile(
        self,
        profile: AgentCliProfile,
    ) -> AgentCliProfileResult:
        """Create or replace a validated, credential-free agent profile."""
        profile.validate()
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO odessus_agent_cli_profiles ("
                        "id, display_name, executable, version_argv, "
                        "launch_argv_template, readiness"
                        ") VALUES (%s, %s, %s, %s::jsonb, %s::jsonb, %s) "
                        "ON CONFLICT (id) DO UPDATE SET "
                        "display_name = EXCLUDED.display_name, "
                        "executable = EXCLUDED.executable, "
                        "version_argv = EXCLUDED.version_argv, "
                        "launch_argv_template = EXCLUDED.launch_argv_template, "
                        "readiness = EXCLUDED.readiness, "
                        "updated_at = CURRENT_TIMESTAMP",
                        (
                            profile.id,
                            profile.display_name,
                            str(profile.executable),
                            json.dumps(profile.version_argv),
                            json.dumps(profile.launch_argv_template),
                            profile.readiness.value,
                        ),
                    )
        except Exception:
            return AgentCliProfileResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        return AgentCliProfileResult(available=True, profile=profile)

    def get_agent_profile(self, profile_id: UUID) -> AgentCliProfileResult:
        """Load one agent profile; an unavailable store is never an absent profile."""
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT id, display_name, executable, version_argv, "
                        "launch_argv_template, readiness "
                        "FROM odessus_agent_cli_profiles WHERE id = %s",
                        (profile_id,),
                    )
                    row = cursor.fetchone()
        except Exception:
            return AgentCliProfileResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        if row is None:
            return AgentCliProfileResult(available=True)

        try:
            profile = AgentCliProfile(
                id=UUID(str(row[0])),
                display_name=str(row[1]),
                executable=Path(str(row[2])),
                version_argv=self._deserialize_argv(row[3]),
                launch_argv_template=self._deserialize_argv(row[4]),
                readiness=AgentProfileReadiness(str(row[5])),
            )
            profile.validate()
        except (IndexError, TypeError, ValueError):
            return AgentCliProfileResult(
                available=True,
                reason="stored agent profile is invalid",
            )

        return AgentCliProfileResult(available=True, profile=profile)

    def list_agent_profiles(self) -> AgentCliProfileListResult:
        """List persisted credential-free profiles, newest first."""
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT id, display_name, executable, version_argv, "
                        "launch_argv_template, readiness FROM odessus_agent_cli_profiles "
                        "ORDER BY created_at DESC"
                    )
                    rows = cursor.fetchall()
        except Exception:
            return AgentCliProfileListResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        try:
            profiles = tuple(
                AgentCliProfile(
                    id=UUID(str(row[0])),
                    display_name=str(row[1]),
                    executable=Path(str(row[2])),
                    version_argv=self._deserialize_argv(row[3]),
                    launch_argv_template=self._deserialize_argv(row[4]),
                    readiness=AgentProfileReadiness(str(row[5])),
                )
                for row in rows
            )
            for profile in profiles:
                profile.validate()
        except (IndexError, TypeError, ValueError):
            return AgentCliProfileListResult(
                available=True,
                reason="stored agent profile is invalid",
            )
        return AgentCliProfileListResult(available=True, profiles=profiles)

    def save_extension(self, extension: ExtensionManifest) -> ExtensionResult:
        """Register or replace one local extension manifest."""
        extension.validate()
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO odessus_extensions ("
                        "id, name, version, source_path, kind, content_digest, "
                        "compatible_profile_kinds, status"
                        ") VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s) "
                        "ON CONFLICT (id) DO UPDATE SET "
                        "name = EXCLUDED.name, version = EXCLUDED.version, "
                        "source_path = EXCLUDED.source_path, kind = EXCLUDED.kind, "
                        "content_digest = EXCLUDED.content_digest, "
                        "compatible_profile_kinds = EXCLUDED.compatible_profile_kinds, "
                        "status = EXCLUDED.status, updated_at = CURRENT_TIMESTAMP",
                        (
                            extension.id,
                            extension.name,
                            extension.version,
                            str(extension.source_path),
                            extension.kind,
                            extension.content_digest,
                            json.dumps(list(extension.compatible_profile_kinds)),
                            extension.status,
                        ),
                    )
        except Exception:
            return ExtensionResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )
        return ExtensionResult(available=True, extension=extension)

    def list_extensions(self) -> ExtensionListResult:
        """List registered local extension manifests, newest first."""
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT id, name, version, source_path, kind, content_digest, "
                        "compatible_profile_kinds, status FROM odessus_extensions "
                        "ORDER BY created_at DESC"
                    )
                    rows = cursor.fetchall()
        except Exception:
            return ExtensionListResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        try:
            extensions = tuple(self._deserialize_extension(row) for row in rows)
        except (IndexError, TypeError, ValueError):
            return ExtensionListResult(
                available=True,
                reason="stored extension manifest is invalid",
            )
        return ExtensionListResult(available=True, extensions=extensions)

    def get_approval_request(self, request_id: UUID) -> ApprovalRequestResult:
        """Load one approval request without conflating absence and outage."""
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT id, session_id, capability, scope, justification, "
                        "requested_at, expires_at, status "
                        "FROM odessus_capability_requests WHERE id = %s",
                        (request_id,),
                    )
                    row = cursor.fetchone()
        except Exception:
            return ApprovalRequestResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        if row is None:
            return ApprovalRequestResult(available=True)
        try:
            request = self._deserialize_approval_request(row)
        except (IndexError, TypeError, ValueError):
            return ApprovalRequestResult(
                available=True,
                reason="stored approval request is invalid",
            )
        return ApprovalRequestResult(available=True, request=request)

    def list_pending_approvals(
        self,
        *,
        now: datetime,
    ) -> ApprovalRequestListResult:
        """List unexpired pending requests in operator decision order."""
        if now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT id, session_id, capability, scope, justification, "
                        "requested_at, expires_at, status "
                        "FROM odessus_capability_requests "
                        "WHERE status = 'pending' AND expires_at > %s "
                        "ORDER BY requested_at, id",
                        (now,),
                    )
                    rows = cursor.fetchall()
        except Exception:
            return ApprovalRequestListResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        try:
            requests = tuple(self._deserialize_approval_request(row) for row in rows)
        except (IndexError, TypeError, ValueError):
            return ApprovalRequestListResult(
                available=True,
                reason="stored approval request is invalid",
            )
        return ApprovalRequestListResult(available=True, requests=requests)

    def expire_approval_request(
        self,
        request_id: UUID,
        *,
        now: datetime,
    ) -> ApprovalRequestResult:
        """Expire a due pending request and resume its waiting session."""
        if now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")

        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT r.session_id, s.state "
                        "FROM odessus_capability_requests AS r "
                        "JOIN odessus_managed_sessions AS s ON s.id = r.session_id "
                        "WHERE r.id = %s AND r.status = 'pending' "
                        "AND r.expires_at <= %s FOR UPDATE OF r, s",
                        (request_id, now),
                    )
                    row = cursor.fetchone()
                    if row is None:
                        return ApprovalRequestResult(
                            available=True,
                            reason="approval request is not expirable",
                        )

                    session_id = UUID(str(row[0]))
                    if ManagedSessionState(str(row[1])) != ManagedSessionState.APPROVAL_PENDING:
                        return ApprovalRequestResult(
                            available=True,
                            reason="managed session is not awaiting approval",
                        )
                    cursor.execute(
                        "UPDATE odessus_capability_requests "
                        "SET status = 'expired', decision_reason = 'approval expired', "
                        "updated_at = CURRENT_TIMESTAMP WHERE id = %s",
                        (request_id,),
                    )
                    cursor.execute(
                        "UPDATE odessus_managed_sessions "
                        "SET state = 'running', updated_at = CURRENT_TIMESTAMP "
                        "WHERE id = %s AND state = 'approval_pending'",
                        (session_id,),
                    )
        except Exception:
            return ApprovalRequestResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        return ApprovalRequestResult(available=True)

    def deny_approval_request(
        self,
        request_id: UUID,
        reason: str,
    ) -> ApprovalRequestResult:
        """Record a bounded denial and resume its waiting session."""
        if not reason.strip() or len(reason) > 500:
            raise ValueError("denial reason must contain at most 500 characters")

        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT r.session_id, s.state "
                        "FROM odessus_capability_requests AS r "
                        "JOIN odessus_managed_sessions AS s ON s.id = r.session_id "
                        "WHERE r.id = %s AND r.status = 'pending' "
                        "AND r.expires_at > CURRENT_TIMESTAMP FOR UPDATE OF r, s",
                        (request_id,),
                    )
                    row = cursor.fetchone()
                    if row is None:
                        return ApprovalRequestResult(
                            available=True,
                            reason="approval request is not deniable",
                        )

                    session_id = UUID(str(row[0]))
                    if ManagedSessionState(str(row[1])) != ManagedSessionState.APPROVAL_PENDING:
                        return ApprovalRequestResult(
                            available=True,
                            reason="managed session is not awaiting approval",
                        )
                    cursor.execute(
                        "UPDATE odessus_capability_requests "
                        "SET status = 'denied', decision_reason = %s, "
                        "updated_at = CURRENT_TIMESTAMP WHERE id = %s",
                        (reason, request_id),
                    )
                    cursor.execute(
                        "UPDATE odessus_managed_sessions "
                        "SET state = 'running', updated_at = CURRENT_TIMESTAMP "
                        "WHERE id = %s AND state = 'approval_pending'",
                        (session_id,),
                    )
        except Exception:
            return ApprovalRequestResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        return ApprovalRequestResult(available=True)

    def approve_approval_request(
        self,
        grant: ApprovalGrant,
    ) -> ApprovalGrantResult:
        """Grant an unexpired pending request and resume its waiting session."""
        grant.validate()
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT r.session_id, r.scope, r.expires_at, s.state "
                        "FROM odessus_capability_requests AS r "
                        "JOIN odessus_managed_sessions AS s ON s.id = r.session_id "
                        "WHERE r.id = %s AND r.status = 'pending' "
                        "AND r.expires_at > CURRENT_TIMESTAMP FOR UPDATE OF r, s",
                        (grant.request_id,),
                    )
                    row = cursor.fetchone()
                    if row is None:
                        return ApprovalGrantResult(
                            available=True,
                            reason="approval request is not grantable",
                        )

                    request_session_id = UUID(str(row[0]))
                    request_scope = row[1]
                    request_expires_at = row[2]
                    session_state = ManagedSessionState(str(row[3]))
                    if (
                        grant.session_id != request_session_id
                        or grant.scope != request_scope
                        or grant.expires_at > request_expires_at
                    ):
                        return ApprovalGrantResult(
                            available=True,
                            reason="approval grant exceeds request scope",
                        )
                    if session_state != ManagedSessionState.APPROVAL_PENDING:
                        return ApprovalGrantResult(
                            available=True,
                            reason="managed session is not awaiting approval",
                        )

                    cursor.execute(
                        "UPDATE odessus_capability_requests "
                        "SET status = 'approved', updated_at = CURRENT_TIMESTAMP "
                        "WHERE id = %s",
                        (grant.request_id,),
                    )
                    cursor.execute(
                        "INSERT INTO odessus_approval_grants ("
                        "id, request_id, session_id, scope, one_use, expires_at, "
                        "decision_at, approved_by"
                        ") VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s, %s)",
                        (
                            grant.id,
                            grant.request_id,
                            grant.session_id,
                            json.dumps(grant.scope),
                            grant.one_use,
                            grant.expires_at,
                            grant.decision_at,
                            grant.approved_by,
                        ),
                    )
                    cursor.execute(
                        "UPDATE odessus_managed_sessions "
                        "SET state = 'running', updated_at = CURRENT_TIMESTAMP "
                        "WHERE id = %s AND state = 'approval_pending'",
                        (grant.session_id,),
                    )
        except Exception:
            return ApprovalGrantResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        return ApprovalGrantResult(available=True, grant=grant)

    def submit_approval_request(
        self,
        request: ApprovalRequest,
    ) -> ApprovalRequestResult:
        """Persist a pending request only while its session is running."""
        request.validate()
        if request.status != ApprovalStatus.PENDING:
            raise ValueError("new approval requests must be pending")

        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE odessus_managed_sessions "
                        "SET state = 'approval_pending', updated_at = CURRENT_TIMESTAMP "
                        "WHERE id = %s AND state = 'running' RETURNING id",
                        (request.session_id,),
                    )
                    if cursor.fetchone() is None:
                        return ApprovalRequestResult(
                            available=True,
                            reason="managed session is not awaiting approval",
                        )
                    cursor.execute(
                        "INSERT INTO odessus_capability_requests ("
                        "id, session_id, capability, scope, justification, "
                        "requested_at, expires_at, status"
                        ") VALUES (%s, %s, %s, %s::jsonb, %s, %s, %s, %s) "
                        "ON CONFLICT (id) DO NOTHING RETURNING id",
                        (
                            request.id,
                            request.session_id,
                            request.capability.value,
                            json.dumps(request.scope),
                            request.justification,
                            request.requested_at,
                            request.expires_at,
                            request.status.value,
                        ),
                    )
                    if cursor.fetchone() is None:
                        return ApprovalRequestResult(
                            available=True,
                            reason="approval request already exists",
                        )
        except Exception:
            return ApprovalRequestResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        return ApprovalRequestResult(available=True, request=request)

    def list_managed_sessions(self) -> ManagedSessionListResult:
        """List validated durable sessions, newest first."""
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT id, profile_id, repository, workspace, prompt_digest, "
                        "execution_mode, isolation_mode, state, process_id, "
                        "evidence_directory, created_at FROM odessus_managed_sessions "
                        "ORDER BY created_at DESC"
                    )
                    rows = cursor.fetchall()
        except Exception:
            return ManagedSessionListResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        try:
            sessions = tuple(self._deserialize_session(row) for row in rows)
        except (IndexError, TypeError, ValueError):
            return ManagedSessionListResult(
                available=True,
                reason="stored managed session is invalid",
            )
        return ManagedSessionListResult(available=True, sessions=sessions)

    def create_managed_session(
        self,
        session: ManagedSession,
    ) -> ManagedSessionResult:
        """Persist a new queued session exactly once."""
        session.validate()
        if session.state != ManagedSessionState.QUEUED:
            raise ValueError("new managed sessions must be queued")

        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO odessus_managed_sessions ("
                        "id, profile_id, repository, workspace, prompt_digest, "
                        "execution_mode, isolation_mode, state, process_id, "
                        "evidence_directory"
                        ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (id) DO NOTHING RETURNING id",
                        (
                            session.id,
                            session.profile_id,
                            str(session.repository),
                            str(session.workspace),
                            session.prompt_digest,
                            session.execution_mode.value,
                            session.isolation_mode.value,
                            session.state.value,
                            session.process_id,
                            str(session.evidence_directory),
                        ),
                    )
                    created = cursor.fetchone() is not None
        except psycopg.IntegrityError as error:
            return ManagedSessionResult(
                available=True,
                reason=f"database constraint violation: {type(error).__name__}",
            )
        except Exception:
            return ManagedSessionResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        if not created:
            return ManagedSessionResult(
                available=True,
                reason="managed session already exists",
            )
        return ManagedSessionResult(available=True, session=session)

    def reserve_managed_session(
        self,
        session: ManagedSession,
        *,
        max_active_sessions: int,
    ) -> ManagedSessionResult:
        """Atomically reserve one durable active-session slot."""
        session.validate()
        if session.state != ManagedSessionState.QUEUED:
            raise ValueError("new managed sessions must be queued")
        if max_active_sessions <= 0:
            raise ValueError("max_active_sessions must be positive")

        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_xact_lock(839104117)")
                    cursor.execute(
                        "SELECT COUNT(*) FROM odessus_managed_sessions "
                        "WHERE state IN ('queued', 'running', 'approval_pending')"
                    )
                    row = cursor.fetchone()
                    if row is None or int(row[0]) >= max_active_sessions:
                        return ManagedSessionResult(
                            available=True,
                            reason="session capacity reached",
                        )
                    cursor.execute(
                        "INSERT INTO odessus_managed_sessions ("
                        "id, profile_id, repository, workspace, prompt_digest, "
                        "execution_mode, isolation_mode, state, process_id, "
                        "evidence_directory"
                        ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (id) DO NOTHING RETURNING id",
                        (
                            session.id,
                            session.profile_id,
                            str(session.repository),
                            str(session.workspace),
                            session.prompt_digest,
                            session.execution_mode.value,
                            session.isolation_mode.value,
                            session.state.value,
                            session.process_id,
                            str(session.evidence_directory),
                        ),
                    )
                    created = cursor.fetchone() is not None
        except psycopg.IntegrityError as error:
            return ManagedSessionResult(
                available=True,
                reason=f"database constraint violation: {type(error).__name__}",
            )
        except Exception:
            return ManagedSessionResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        if not created:
            return ManagedSessionResult(
                available=True,
                reason="managed session already exists",
            )
        return ManagedSessionResult(available=True, session=session)

    def mark_managed_session_running(
        self,
        session_id: UUID,
        *,
        process_id: int,
    ) -> ManagedSessionResult:
        """Record a supervisor-owned PID when a queued session starts."""
        if process_id <= 0:
            raise ValueError("process_id must be positive")

        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE odessus_managed_sessions "
                        "SET state = 'running', process_id = %s, "
                        "started_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
                        "WHERE id = %s AND state = 'queued' RETURNING id",
                        (process_id, session_id),
                    )
                    started = cursor.fetchone() is not None
        except Exception:
            return ManagedSessionResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        if not started:
            return ManagedSessionResult(
                available=True,
                reason="managed session is not startable",
            )
        return ManagedSessionResult(available=True)

    def finish_managed_session(
        self,
        session_id: UUID,
        *,
        state: ManagedSessionState,
    ) -> ManagedSessionResult:
        """Finish an active session without overwriting a concurrent cancellation."""
        if state not in {
            ManagedSessionState.COMPLETED,
            ManagedSessionState.FAILED,
            ManagedSessionState.EXPIRED,
        }:
            raise ValueError("finished session state must be terminal")

        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE odessus_managed_sessions "
                        "SET state = %s, process_id = NULL, "
                        "finished_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
                        "WHERE id = %s "
                        "AND state IN ('queued', 'running', 'approval_pending') "
                        "RETURNING id",
                        (state.value, session_id),
                    )
                    finished = cursor.fetchone() is not None
        except Exception:
            return ManagedSessionResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        if not finished:
            return ManagedSessionResult(
                available=True,
                reason="managed session is not finishable",
            )
        return ManagedSessionResult(available=True)

    def cancel_managed_session(self, session_id: UUID) -> ManagedSessionResult:
        """Atomically cancel an active session; terminal sessions stay terminal."""
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "UPDATE odessus_managed_sessions "
                        "SET state = 'cancelled', process_id = NULL, "
                        "finished_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
                        "WHERE id = %s "
                        "AND state IN ('queued', 'running', 'approval_pending') "
                        "RETURNING id",
                        (session_id,),
                    )
                    cancelled = cursor.fetchone() is not None
        except Exception:
            return ManagedSessionResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        if not cancelled:
            return ManagedSessionResult(
                available=True,
                reason="managed session is not cancellable",
            )
        return ManagedSessionResult(available=True)

    def delete_managed_session(self, session_id: UUID) -> ManagedSessionResult:
        """Delete a managed session and its dependent approval records."""
        try:
            with self._connect(self._conninfo(), connect_timeout=2) as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT id, profile_id, repository, workspace, prompt_digest, "
                        "execution_mode, isolation_mode, state, process_id, "
                        "evidence_directory, created_at FROM odessus_managed_sessions "
                        "WHERE id = %s",
                        (session_id,),
                    )
                    row = cursor.fetchone()
                    if row is None:
                        return ManagedSessionResult(
                            available=True,
                            reason="managed session not found",
                        )
                    session = self._deserialize_session(row)
                    cursor.execute(
                        "DELETE FROM odessus_approval_grants WHERE session_id = %s",
                        (session_id,),
                    )
                    cursor.execute(
                        "DELETE FROM odessus_capability_requests WHERE session_id = %s",
                        (session_id,),
                    )
                    cursor.execute(
                        "DELETE FROM odessus_managed_sessions WHERE id = %s",
                        (session_id,),
                    )
        except Exception:
            return ManagedSessionResult(
                available=False,
                reason="PostgreSQL control store is unavailable",
            )

        return ManagedSessionResult(available=True, session=session)

    @staticmethod
    def _deserialize_extension(row: tuple[object, ...]) -> ExtensionManifest:
        compatible = row[6]
        if isinstance(compatible, str):
            compatible = json.loads(compatible)
        if not isinstance(compatible, (list, tuple)):
            raise ValueError("stored extension compatibility is invalid")
        extension = ExtensionManifest(
            id=UUID(str(row[0])),
            name=str(row[1]),
            version=str(row[2]),
            source_path=Path(str(row[3])),
            kind=str(row[4]),
            content_digest=str(row[5]),
            compatible_profile_kinds=tuple(compatible),
            status=str(row[7]),
        )
        extension.validate()
        return extension

    @staticmethod
    def _deserialize_approval_request(row: tuple[object, ...]) -> ApprovalRequest:
        scope_value = row[3]
        if isinstance(scope_value, str):
            scope_value = json.loads(scope_value)
        if not isinstance(scope_value, Mapping):
            raise ValueError("stored approval scope is invalid")
        request = ApprovalRequest(
            id=UUID(str(row[0])),
            session_id=UUID(str(row[1])),
            capability=Capability(str(row[2])),
            scope=dict(scope_value),
            justification=str(row[4]),
            requested_at=row[5],
            expires_at=row[6],
            status=ApprovalStatus(str(row[7])),
        )
        request.validate()
        return request

    @staticmethod
    def _deserialize_session(row: tuple[object, ...]) -> ManagedSession:
        session = ManagedSession(
            id=UUID(str(row[0])),
            profile_id=UUID(str(row[1])),
            repository=Path(str(row[2])),
            workspace=Path(str(row[3])),
            prompt_digest=str(row[4]),
            execution_mode=ExecutionMode(str(row[5])),
            isolation_mode=IsolationMode(str(row[6])),
            state=ManagedSessionState(str(row[7])),
            process_id=int(row[8]) if row[8] is not None else None,
            evidence_directory=Path(str(row[9])),
            created_at=row[10] if len(row) > 10 and isinstance(row[10], datetime) else None,
        )
        session.validate()
        return session

    @staticmethod
    def _deserialize_argv(value: object) -> tuple[str, ...]:
        if not isinstance(value, (list, tuple)):
            raise ValueError("stored argv must be an array")
        return tuple(value)

    def _conninfo(self) -> str:
        return f"host={self.socket_directory} dbname={self.database}"
