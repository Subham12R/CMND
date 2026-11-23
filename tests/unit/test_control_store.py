import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID

from odessus.control_store import ControlStore
from odessus.models import (
    AgentCliProfile,
    AgentProfileReadiness,
    ExecutionMode,
    IsolationMode,
    ManagedSession,
    ManagedSessionState,
    ApprovalGrant,
    ApprovalRequest,
    ApprovalStatus,
    Capability,
)
from odessus.extensions import ExtensionManifest


class _Cursor:
    def __init__(self, row):
        self._row = row
        self.executed: list[str] = []
        self.parameters: list[tuple[object, ...] | None] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, query, parameters=None):
        self.executed.append(query)
        self.parameters.append(parameters)

    def fetchone(self):
        return self._row


class _Connection:
    def __init__(self, row):
        self.cursor_instance = _Cursor(row)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def cursor(self):
        return self.cursor_instance


class _SequenceCursor:
    def __init__(self, rows, *, all_rows=None):
        self._rows = iter(rows)
        self._all_rows = list(all_rows or [])
        self.executed: list[str] = []
        self.parameters: list[tuple[object, ...] | None] = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, query, parameters=None):
        self.executed.append(query)
        self.parameters.append(parameters)

    def fetchone(self):
        return next(self._rows)

    def fetchall(self):
        return self._all_rows


class _SequenceConnection:
    def __init__(self, rows, *, all_rows=None):
        self.cursor_instance = _SequenceCursor(rows, all_rows=all_rows)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def cursor(self):
        return self.cursor_instance


class ControlStoreHealthTests(unittest.TestCase):
    def test_health_reports_ready_for_unix_socket_postgres_with_pgvector(self):
        calls = []
        connection = _Connection(("0.8.6",))

        def connect(conninfo, *, connect_timeout):
            calls.append((conninfo, connect_timeout))
            return connection

        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=connect,
        )

        health = store.health()

        self.assertTrue(health.available)
        self.assertEqual(health.database, "odessus")
        self.assertEqual(health.vector_version, "0.8.6")
        self.assertIsNone(health.reason)
        self.assertEqual(calls, [("host=/private/tmp/odessus-postgres dbname=odessus", 2)])
        self.assertIn("pg_extension", connection.cursor_instance.executed[0])

    def test_health_reports_named_unavailable_state_when_pgvector_is_missing(self):
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: _Connection(None),
        )

        health = store.health()

        self.assertFalse(health.available)
        self.assertIsNone(health.vector_version)
        self.assertEqual(health.reason, "pgvector extension is missing")

    def test_health_hides_connection_details_when_postgres_is_unavailable(self):
        def unavailable(conninfo, *, connect_timeout):
            raise RuntimeError(f"cannot reach {conninfo}")

        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=unavailable,
        )

        health = store.health()

        self.assertFalse(health.available)
        self.assertEqual(health.reason, "PostgreSQL control store is unavailable")


class ControlStoreProfileTests(unittest.TestCase):
    def test_save_upserts_a_validated_agent_profile(self):
        connection = _SequenceConnection([])
        profile = AgentCliProfile(
            id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            display_name="Local Pi",
            executable=Path("/opt/homebrew/bin/pi"),
            version_argv=("--version",),
            launch_argv_template=("--print", "{prompt}"),
            readiness=AgentProfileReadiness.CONNECTED,
        )
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.save_agent_profile(profile)

        self.assertTrue(result.available)
        self.assertEqual(result.profile, profile)
        query = connection.cursor_instance.executed[0]
        self.assertIn("odessus_agent_cli_profiles", query)
        self.assertIn("ON CONFLICT", query)
        self.assertNotIn("/opt/homebrew/bin/pi", query)

    def test_get_agent_profile_rehydrates_a_validated_profile(self):
        profile_id = UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        connection = _SequenceConnection(
            [
                (
                    profile_id,
                    "Local Pi",
                    "/opt/homebrew/bin/pi",
                    ["--version"],
                    ["--print", "{prompt}"],
                    "connected",
                )
            ]
        )
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.get_agent_profile(profile_id)

        self.assertTrue(result.available)
        self.assertIsNotNone(result.profile)
        self.assertEqual(result.profile.executable, Path("/opt/homebrew/bin/pi"))
        self.assertEqual(result.profile.readiness, AgentProfileReadiness.CONNECTED)


class ControlStoreApprovalTests(unittest.TestCase):
    def test_approve_request_persists_exact_one_use_grant_and_resumes_session(self):
        now = datetime(2026, 8, 27, 12, tzinfo=timezone.utc)
        request_id = UUID("e1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        session_id = UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        grant = ApprovalGrant(
            id=UUID("f1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            request_id=request_id,
            session_id=session_id,
            scope={"paths": ["src/"]},
            expires_at=now + timedelta(minutes=5),
            decision_at=now + timedelta(seconds=1),
        )
        connection = _SequenceConnection(
            [(session_id, {"paths": ["src/"]}, now + timedelta(minutes=5), "approval_pending")]
        )
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.approve_approval_request(grant)

        self.assertTrue(result.available)
        self.assertEqual(result.grant, grant)
        queries = "\n".join(connection.cursor_instance.executed)
        self.assertIn("FOR UPDATE", queries)
        self.assertIn("INSERT INTO odessus_approval_grants", queries)
        self.assertIn("status = 'approved'", queries)
        self.assertIn("state = 'running'", queries)

    def test_expire_request_records_expiry_and_resumes_waiting_session(self):
        request_id = UUID("e1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        session_id = UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        now = datetime(2026, 8, 27, 12, 6, tzinfo=timezone.utc)
        connection = _SequenceConnection([(session_id, "approval_pending")])
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.expire_approval_request(request_id, now=now)

        self.assertTrue(result.available)
        queries = "\n".join(connection.cursor_instance.executed)
        self.assertIn("expires_at <= %s", queries)
        self.assertIn("status = 'expired'", queries)
        self.assertIn("approval expired", queries)
        self.assertIn("state = 'running'", queries)

    def test_expire_rejects_naive_clock_before_database_access(self):
        calls = []
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda *args, **kwargs: calls.append((args, kwargs)),
        )

        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            store.expire_approval_request(
                UUID("e1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
                now=datetime(2026, 8, 27, 12, 6),
            )

        self.assertEqual(calls, [])

    def test_cancellation_wins_over_approval_race(self):
        now = datetime(2026, 8, 27, 12, tzinfo=timezone.utc)
        session_id = UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        grant = ApprovalGrant(
            id=UUID("f1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            request_id=UUID("e1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            session_id=session_id,
            scope={"paths": ["src/"]},
            expires_at=now + timedelta(minutes=5),
            decision_at=now + timedelta(seconds=1),
        )
        connection = _SequenceConnection([(
            session_id,
            {"paths": ["src/"]},
            now + timedelta(minutes=5),
            "cancelled",
        )])
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.approve_approval_request(grant)

        self.assertEqual(result.reason, "managed session is not awaiting approval")
        self.assertEqual(len(connection.cursor_instance.executed), 1)

    def test_list_pending_approvals_rehydrates_unexpired_requests_oldest_first(self):
        requested_at = datetime(2026, 8, 27, 12, tzinfo=timezone.utc)
        request_id = UUID("e1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        session_id = UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        connection = _SequenceConnection(
            [],
            all_rows=[(
                request_id,
                session_id,
                "workspace_write",
                {"paths": ["src/"]},
                "Update the implementation.",
                requested_at,
                requested_at + timedelta(minutes=5),
                "pending",
            )],
        )
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.list_pending_approvals(now=requested_at)

        self.assertTrue(result.available)
        self.assertEqual(result.requests[0].id, request_id)
        query = connection.cursor_instance.executed[0]
        self.assertIn("expires_at > %s", query)
        self.assertIn("ORDER BY requested_at", query)

    def test_get_approval_request_rehydrates_one_request(self):
        requested_at = datetime(2026, 8, 27, 12, tzinfo=timezone.utc)
        request_id = UUID("e1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        session_id = UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        connection = _SequenceConnection([(
            request_id,
            session_id,
            "network",
            {"hosts": ["example.test"]},
            "Fetch a declared dependency.",
            requested_at,
            requested_at + timedelta(minutes=5),
            "pending",
        )])
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.get_approval_request(request_id)

        self.assertTrue(result.available)
        self.assertEqual(result.request.capability, Capability.NETWORK)
        self.assertEqual(result.request.scope, {"hosts": ["example.test"]})

    def test_deny_request_records_reason_and_resumes_waiting_session(self):
        request_id = UUID("e1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        session_id = UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        connection = _SequenceConnection([(session_id, "approval_pending")])
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.deny_approval_request(request_id, "Outside the requested scope.")

        self.assertTrue(result.available)
        queries = "\n".join(connection.cursor_instance.executed)
        self.assertIn("FOR UPDATE", queries)
        self.assertIn("status = 'denied'", queries)
        self.assertIn("decision_reason", queries)
        self.assertIn("state = 'running'", queries)

    def test_submit_request_moves_running_session_to_pending_in_one_transaction(self):
        requested_at = datetime(2026, 8, 27, 12, tzinfo=timezone.utc)
        request = ApprovalRequest(
            id=UUID("e1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            session_id=UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            capability=Capability.WORKSPACE_WRITE,
            scope={"paths": ["src/"]},
            justification="Update the requested implementation file.",
            requested_at=requested_at,
            expires_at=requested_at + timedelta(minutes=5),
        )
        connection = _SequenceConnection([(request.session_id,), (request.id,)])
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.submit_approval_request(request)

        self.assertTrue(result.available)
        self.assertEqual(result.request, request)
        queries = "\n".join(connection.cursor_instance.executed)
        self.assertIn("state = 'approval_pending'", queries)
        self.assertIn("state = 'running'", queries)
        self.assertIn("INSERT INTO odessus_capability_requests", queries)


class ControlStoreExtensionTests(unittest.TestCase):
    def test_save_extension_upserts_metadata_without_source_contents(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "skill.md"
            source.write_text("fixture", encoding="utf-8")
            manifest = ExtensionManifest(
                id=UUID("25c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
                name="fixture skill",
                version="1.0.0",
                source_path=source,
                kind="skill",
                content_digest="a" * 64,
                compatible_profile_kinds=("pi",),
            )
            connection = _SequenceConnection([])
            store = ControlStore(
                socket_directory=Path("/private/tmp/odessus-postgres"),
                database="odessus",
                connect=lambda conninfo, *, connect_timeout: connection,
            )

            result = store.save_extension(manifest)

        self.assertTrue(result.available)
        self.assertEqual(result.extension, manifest)
        query = connection.cursor_instance.executed[0]
        self.assertIn("odessus_extensions", query)
        self.assertIn("ON CONFLICT", query)
        self.assertNotIn("fixture", query)

    def test_list_extensions_rehydrates_validated_metadata(self):
        extension_id = UUID("25c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "skill.md"
            source.write_text("fixture", encoding="utf-8")
            connection = _SequenceConnection(
                [],
                all_rows=[(
                    extension_id,
                    "fixture skill",
                    "1.0.0",
                    str(source),
                    "skill",
                    "a" * 64,
                    ["pi"],
                    "registered",
                )],
            )
            store = ControlStore(
                socket_directory=Path("/private/tmp/odessus-postgres"),
                database="odessus",
                connect=lambda conninfo, *, connect_timeout: connection,
            )

            result = store.list_extensions()

        self.assertTrue(result.available)
        self.assertEqual(result.extensions[0].id, extension_id)
        self.assertEqual(result.extensions[0].compatible_profile_kinds, ("pi",))
        self.assertIn("ORDER BY created_at DESC", connection.cursor_instance.executed[0])


class ControlStoreSessionTests(unittest.TestCase):
    def test_list_sessions_rehydrates_newest_first_durable_records(self):
        profile_id = UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        session_id = UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        connection = _SequenceConnection(
            [],
            all_rows=[
                (
                    session_id,
                    profile_id,
                    "/tmp/repository",
                    "/tmp/workspace",
                    "a" * 64,
                    "trusted_host",
                    "trusted_host",
                    "queued",
                    None,
                    "/tmp/evidence",
                )
            ],
        )
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.list_managed_sessions()

        self.assertTrue(result.available)
        self.assertEqual(result.sessions[0].id, session_id)
        self.assertEqual(result.sessions[0].state, ManagedSessionState.QUEUED)
        self.assertIn("ORDER BY created_at DESC", connection.cursor_instance.executed[0])

    def test_mark_running_sets_pid_only_for_queued_session(self):
        session_id = UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        connection = _SequenceConnection([(session_id,)])
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.mark_managed_session_running(session_id, process_id=1234)

        self.assertTrue(result.available)
        query = connection.cursor_instance.executed[0]
        self.assertIn("state = 'running'", query)
        self.assertIn("state = 'queued'", query)
        self.assertEqual(connection.cursor_instance.parameters[0], (1234, session_id))

    def test_capacity_reservation_refuses_a_fifth_active_session_atomically(self):
        session = ManagedSession(
            id=UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            profile_id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            repository=Path("/tmp/repository"),
            workspace=Path("/tmp/workspace"),
            prompt_digest="a" * 64,
            execution_mode=ExecutionMode.TRUSTED_HOST,
            isolation_mode=IsolationMode.TRUSTED_HOST,
            evidence_directory=Path("/tmp/evidence"),
        )
        connection = _SequenceConnection([(4,)])
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.reserve_managed_session(session, max_active_sessions=4)

        self.assertTrue(result.available)
        self.assertIsNone(result.session)
        self.assertEqual(result.reason, "session capacity reached")
        queries = "\n".join(connection.cursor_instance.executed)
        self.assertIn("pg_advisory_xact_lock", queries)
        self.assertIn("approval_pending", queries)
        self.assertNotIn("INSERT INTO odessus_managed_sessions", queries)

    def test_capacity_reservation_inserts_when_a_slot_is_available(self):
        session = ManagedSession(
            id=UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            profile_id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            repository=Path("/tmp/repository"),
            workspace=Path("/tmp/workspace"),
            prompt_digest="a" * 64,
            execution_mode=ExecutionMode.TRUSTED_HOST,
            isolation_mode=IsolationMode.TRUSTED_HOST,
            evidence_directory=Path("/tmp/evidence"),
        )
        connection = _SequenceConnection([(3,), (session.id,)])
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.reserve_managed_session(session, max_active_sessions=4)

        self.assertTrue(result.available)
        self.assertEqual(result.session, session)
        queries = "\n".join(connection.cursor_instance.executed)
        self.assertIn("INSERT INTO odessus_managed_sessions", queries)

    def test_finishing_a_session_cannot_overwrite_cancellation(self):
        session_id = UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        connection = _SequenceConnection([None])
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.finish_managed_session(
            session_id,
            state=ManagedSessionState.COMPLETED,
        )

        self.assertTrue(result.available)
        self.assertEqual(result.reason, "managed session is not finishable")
        query = connection.cursor_instance.executed[0]
        self.assertIn("state IN ('queued', 'running', 'approval_pending')", query)

    def test_create_and_cancel_session_use_atomic_state_changes(self):
        session = ManagedSession(
            id=UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            profile_id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            repository=Path("/tmp/repository"),
            workspace=Path("/tmp/workspace"),
            prompt_digest="a" * 64,
            execution_mode=ExecutionMode.TRUSTED_HOST,
            isolation_mode=IsolationMode.TRUSTED_HOST,
            evidence_directory=Path("/tmp/evidence"),
        )
        connection = _SequenceConnection([(session.id,), None])
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        created = store.create_managed_session(session)
        cancelled = store.cancel_managed_session(session.id)

        self.assertTrue(created.available)
        self.assertEqual(created.session, session)
        self.assertTrue(cancelled.available)
        self.assertIsNone(cancelled.session)
        queries = "\n".join(connection.cursor_instance.executed)
        self.assertIn("INSERT INTO odessus_managed_sessions", queries)
        self.assertIn("ON CONFLICT (id) DO NOTHING", queries)
        self.assertIn("state = 'cancelled'", queries)
        self.assertIn("state IN ('queued', 'running', 'approval_pending')", queries)


class ControlStoreMigrationTests(unittest.TestCase):
    def test_initialize_applies_initial_schema_once_and_reports_version(self):
        connection = _SequenceConnection(
            [("0.8.6",), (1,), (2,), (3,), (4,), (5,), (6,), (7,), (8,), (9,), (10,), (10,)]
        )
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        schema = store.initialize()

        self.assertTrue(schema.available)
        self.assertEqual(schema.version, 10)
        self.assertEqual(schema.applied_versions, (1, 2, 3, 4, 5, 6, 7, 8, 9, 10))
        self.assertTrue(schema.initial_migration_applied)
        queries = "\n".join(connection.cursor_instance.executed)
        self.assertIn("odessus_schema_migrations", queries)
        self.assertIn("odessus_agent_cli_profiles", queries)
        self.assertIn("odessus_managed_sessions", queries)
        self.assertIn("odessus_capability_requests", queries)
        self.assertIn("odessus_approval_grants", queries)
        self.assertIn("odessus_extensions", queries)
        self.assertIn("decision_reason", queries)
        self.assertIn("apple_virtualization", queries)
        self.assertIn("docker_sandbox", queries)
        self.assertIn("hyperv", queries)
        self.assertIn("wsl2", queries)
        self.assertIn("ON CONFLICT", queries)

    def test_initialize_reports_existing_schema_without_reapplying_migration(self):
        connection = _SequenceConnection(
            [
                ("0.8.6",),
                (10,),
            ],
            all_rows=[(version,) for version in range(1, 11)],
        )
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        schema = store.initialize()

        self.assertTrue(schema.available)
        self.assertEqual(schema.version, 10)
        self.assertEqual(schema.applied_versions, ())
        self.assertFalse(schema.initial_migration_applied)

    def test_initialize_skips_already_applied_migrations_without_reexecuting_old_constraints(self):
        connection = _SequenceConnection(
            [
                ("0.8.6",),
                (10,),
            ],
            all_rows=[(version,) for version in range(1, 11)],
        )
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        schema = store.initialize()

        self.assertTrue(schema.available)
        queries = "\n".join(connection.cursor_instance.executed)
        self.assertNotIn("ALTER TABLE", queries)
        self.assertNotIn("INSERT INTO odessus_schema_migrations", queries)

    def test_delete_managed_session_removes_grants_requests_and_session(self):
        session_id = UUID("d1c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        profile_id = UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6")
        row = (
            session_id,
            profile_id,
            "/tmp/repository",
            "/tmp/workspace",
            "a" * 64,
            "trusted_host",
            "trusted_host",
            "completed",
            None,
            "/tmp/evidence",
            None,
        )
        connection = _SequenceConnection([row])
        store = ControlStore(
            socket_directory=Path("/private/tmp/odessus-postgres"),
            database="odessus",
            connect=lambda conninfo, *, connect_timeout: connection,
        )

        result = store.delete_managed_session(session_id)

        self.assertTrue(result.available)
        self.assertEqual(result.session.id, session_id)
        queries = "\n".join(connection.cursor_instance.executed)
        self.assertIn("DELETE FROM odessus_approval_grants WHERE session_id = %s", queries)
        self.assertIn("DELETE FROM odessus_capability_requests WHERE session_id = %s", queries)
        self.assertIn("DELETE FROM odessus_managed_sessions WHERE id = %s", queries)


if __name__ == "__main__":
    unittest.main()
