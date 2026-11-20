from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from odessus.evidence import EvidenceWriter, _json_default
from odessus.models import (
    BackendKind,
    ExecutionRequest,
    ExecutionResult,
    ExecutionTier,
    Executor,
    PolicyDecision,
    TaskRequirements,
)
from odessus.policy import decide
from odessus.profile import profile_repository
from odessus.git_context import inspect_git
from odessus.merkle import MerkleTree
from odessus.workspace import create_workspace, hash_tree


DEFAULT_MAX_CONCURRENT_SESSIONS = 4


@dataclass(frozen=True, slots=True)
class SessionOutcome:
    session_id: str
    decision: PolicyDecision
    result: ExecutionResult
    original_unchanged: bool
    cleanup_status: str  # "clean" | "incomplete"
    session_directory: Path


def _decision_document(
    decision: PolicyDecision,
    requirements: TaskRequirements,
    profile,
) -> dict[str, object]:
    return {
        "selected_tier": decision.selected_tier,
        "selected_backend": decision.selected_backend,
        "execution_mode": decision.execution_mode,
        "isolation_mode": decision.isolation_mode,
        "reasons": list(decision.reasons),
        "denied_capabilities": list(decision.denied_capabilities),
        "approval_required": decision.approval_required,
        "task": requirements,
        "profile": profile,
    }


class SessionRunner:
    """Owns one execution end-to-end: policy, workspace, evidence, cleanup.

    The policy engine is the product boundary: this runner never picks a
    different backend when the selected one is missing or refuses. Spec rule 6
    applies — a fresh BLOCKED decision is recorded instead of downgrading.
    """

    def __init__(
        self,
        *,
        sessions_root: Path | None = None,
        executors: Mapping[str, Executor],
        approval_granted: bool = False,
        redact_secrets: tuple[str, ...] = (),
    ) -> None:
        self.sessions_root = (
            sessions_root.expanduser().resolve() if sessions_root else None
        )
        self.executors = dict(executors)
        self.approval_granted = approval_granted
        self._redact_secrets = tuple(v for v in redact_secrets if v)

        override = os.environ.get("ODESSUS_MAX_SESSIONS")
        try:
            max_sessions = (
                int(override) if override else DEFAULT_MAX_CONCURRENT_SESSIONS
            )
        except ValueError:
            max_sessions = DEFAULT_MAX_CONCURRENT_SESSIONS
        self._slots = threading.Semaphore(max(1, max_sessions))

    def run(
        self,
        repository: Path,
        requirements: TaskRequirements,
        *,
        metadata_only: bool = False,
        request: ExecutionRequest | None = None,
        session_id: str | None = None,
    ) -> SessionOutcome:
        # A caller (the control plane) may fix the id so the evidence location
        # is known before the run starts.
        if session_id is not None and not re.fullmatch(r"[0-9a-f]{32}", session_id):
            raise ValueError("session_id must be 32 lowercase hex characters")
        session_id = session_id or uuid.uuid4().hex

        if not self._slots.acquire(blocking=False):
            return self._capacity_rejected(session_id, requirements)

        try:
            return self._run_checked(
                session_id,
                repository,
                requirements,
                metadata_only=metadata_only,
                request=request,
            )
        finally:
            self._slots.release()

    def _session_base(self) -> Path:
        return (
            self.sessions_root
            or Path(tempfile.gettempdir()) / "odessus-sessions"
        )

    def _capacity_rejected(
        self,
        session_id: str,
        requirements: TaskRequirements,
    ) -> SessionOutcome:
        session_directory = self._session_base() / session_id
        evidence = EvidenceWriter(
            session_directory, redact=self._redact_secrets
        )
        decision = PolicyDecision(
            selected_tier=ExecutionTier.BLOCKED,
            selected_backend=BackendKind.NONE,
            reasons=("session capacity reached",),
            denied_capabilities=("concurrent session slot",),
        )
        evidence.record_event(
            "session_rejected", {"reason": "session capacity reached"}
        )
        evidence.write_json(
            "decision.json",
            _decision_document(decision, requirements, None),
        )
        evidence.write_json(
            "result.json",
            {
                "exit_status": "blocked",
                "error": "session capacity reached",
                "cleanup_status": "clean",
            },
        )
        return SessionOutcome(
            session_id=session_id,
            decision=decision,
            result=ExecutionResult("blocked", error="session capacity reached"),
            original_unchanged=True,
            cleanup_status="clean",
            session_directory=session_directory,
        )

    def _run_checked(
        self,
        session_id: str,
        repository: Path,
        requirements: TaskRequirements,
        *,
        metadata_only: bool,
        request: ExecutionRequest | None,
    ) -> SessionOutcome:
        session_directory: Path | None = None
        evidence: EvidenceWriter | None = None
        refusals: list[dict[str, object]] = []
        original_unchanged = False
        cleanup_status = "incomplete"
        backend_cleanup_status = "clean"
        decision: PolicyDecision | None = None
        profile = None

        try:
            profile = profile_repository(repository)
            available_tier2 = tuple(
                bk
                for bk in (
                    BackendKind.APPLE_VIRTUALIZATION,
                    BackendKind.FIRECRACKER,
                    BackendKind.HYPERV,
                    BackendKind.WSL2,
                    BackendKind.DOCKER,
                    BackendKind.DOCKER_SANDBOX,
                )
                if bk.value in self.executors
            )
            decision = decide(
                requirements,
                profile,
                metadata_only=metadata_only,
                approval_granted=self.approval_granted,
                available_tier2_backends=available_tier2 or None,
            )

            base = self._session_base()
            base.mkdir(parents=True, exist_ok=True)
            snapshot = create_workspace(repository, sessions_root=base)
            session_directory = snapshot.workspace_root.parent.rename(
                self._session_base() / session_id
            )

            evidence = EvidenceWriter(
                session_directory, redact=self._redact_secrets
            )
            evidence.record_event(
                "session_created",
                {"input_hash": snapshot.source_hash},
            )
            evidence.write_json(
                "decision.json",
                _decision_document(decision, requirements, profile),
            )
            self._record_git_context(repository, evidence)

            if decision.selected_tier == ExecutionTier.BLOCKED:
                result = ExecutionResult(
                    "blocked",
                    error="; ".join(decision.denied_capabilities)
                    or "policy blocked this request",
                )
            elif decision.selected_tier == ExecutionTier.TIER0:
                result = ExecutionResult("succeeded")
            else:
                before_tree = self._fingerprint(
                    session_directory / "workspace", evidence
                )
                result, refusal, backend_cleanup_status = self._execute_via_backend(
                    decision,
                    request,
                    evidence,
                    session_directory / "workspace",
                    requirements,
                )
                if refusal is not None:
                    refusals.append(refusal)
                self._record_changes(
                    before_tree, session_directory / "workspace", evidence
                )

            original_unchanged = (
                hash_tree(snapshot.source_root, sessions_root=base)
                == snapshot.source_hash
            )
            workspace_cleanup_status = self._cleanup(
                session_directory / "workspace", evidence
            )
            cleanup_status = (
                "clean"
                if backend_cleanup_status == workspace_cleanup_status == "clean"
                else "incomplete"
            )
        except Exception as error:  # observable degraded state, never a crash
            result = ExecutionResult(
                "failed", error=f"{type(error).__name__}: {error}"
            )
            if evidence is not None:
                evidence.record_event(
                    "execution_failed_unexpectedly",
                    {"error": type(error).__name__, "message": str(error)},
                )

        if session_directory is None:
            # Startup failed before any workspace existed; host the failure
            # evidence in its own directory.
            session_directory = self._session_base() / f"{session_id}-failed"
            evidence = EvidenceWriter(session_directory)

        if refusals and decision is not None:
            document = _decision_document(decision, requirements, profile)
            document["refusals"] = refusals
            evidence.write_json("decision.json", document)

        evidence.write_json(
            "result.json",
            {
                "exit_status": result.status,
                "value": result.value,
                "error": result.error,
                "original_unchanged": original_unchanged,
                "cleanup_status": cleanup_status,
                "artifacts": [
                    str(session_directory / "decision.json"),
                    str(evidence.events_path),
                    str(session_directory / "result.json"),
                ],
            },
        )

        final_result = result
        if cleanup_status != "clean" and final_result.status == "succeeded":
            final_result = ExecutionResult(
                "blocked",
                error="session cleanup failed; result marked incomplete",
            )

        return SessionOutcome(
            session_id=session_id,
            decision=decision
            or PolicyDecision(
                selected_tier=ExecutionTier.BLOCKED,
                selected_backend=BackendKind.NONE,
                reasons=("session failed before a policy decision",),
            ),
            result=final_result,
            original_unchanged=original_unchanged,
            cleanup_status=cleanup_status,
            session_directory=session_directory,
        )

    def _record_git_context(self, repository: Path, evidence: EvidenceWriter) -> None:
        """Bind the session to the commit/base it started from (best effort)."""
        try:
            context = inspect_git(repository)
        except Exception as error:  # evidence must never fail a session
            evidence.record_event(
                "evidence_degraded", {"stage": "git_context", "error": type(error).__name__}
            )
            return
        if context is None:
            evidence.record_event("git_context_unavailable", {})
            return
        evidence.write_json("git_context.json", context.document())
        evidence.record_event(
            "git_context_recorded",
            {"head_commit": context.head_commit, "base_ref": context.base_ref},
        )

    def _fingerprint(
        self, workspace_root: Path, evidence: EvidenceWriter
    ) -> MerkleTree | None:
        try:
            return MerkleTree.build(workspace_root, exclude_secrets=False)
        except Exception as error:
            evidence.record_event(
                "evidence_degraded", {"stage": "fingerprint", "error": type(error).__name__}
            )
            return None

    def _record_changes(
        self,
        before: MerkleTree | None,
        workspace_root: Path,
        evidence: EvidenceWriter,
    ) -> None:
        """Record which paths the backend changed; paths and hashes only."""
        if before is None:
            return
        after = self._fingerprint(workspace_root, evidence)
        if after is None:
            return
        document = before.diff(after).document()
        document.update(root_before=before.root_hash, root_after=after.root_hash)
        evidence.write_json("changes.json", document)

    def _execute_via_backend(
        self,
        decision: PolicyDecision,
        request: ExecutionRequest | None,
        evidence: EvidenceWriter,
        workspace_root: Path,
        requirements: TaskRequirements,
    ) -> tuple[ExecutionResult, dict[str, object] | None, str]:
        backend_key = decision.selected_backend.value
        entry = self.executors.get(backend_key)

        # Entries may be concrete executors or factories called with the
        # session workspace root and the task requirements.
        executor = (
            entry(workspace_root, requirements)
            if callable(entry)
            else entry
        )

        if executor is None or request is None:
            reason = (
                f"backend unavailable: {backend_key}"
                if executor is None
                else "no operation requested for an execution tier"
            )
            evidence.record_event(
                "backend_refused_policy_decision", {"reason": reason}
            )
            return (
                ExecutionResult("blocked", error=reason),
                {"reasons": [reason]},
                "clean",
            )

        report = executor.can_run(request)
        if not report.supported:
            evidence.record_event(
                "executor_capability_refused",
                {"reasons": list(report.reasons)},
            )
            return (
                ExecutionResult("blocked", error="; ".join(report.reasons)),
                {"reasons": list(report.reasons)},
                "clean",
            )

        evidence.record_event("backend_started", {"backend": backend_key})
        backend_cleanup_status = "clean"
        try:
            result = executor.execute(request, evidence=evidence)
        except Exception as error:  # observable degraded state
            evidence.record_event(
                "execution_failed",
                {"backend": backend_key, "error": str(error)},
            )
            result = ExecutionResult(
                "failed",
                error=f"{type(error).__name__}: {error}",
            )

        # Backends with long-lived state (e.g. containers) release it here.
        close = getattr(executor, "close", None)
        if callable(close):
            try:
                close()
                evidence.record_event("backend_closed", {"backend": backend_key})
            except Exception as error:  # observable degraded state
                backend_cleanup_status = "incomplete"
                evidence.record_event(
                    "backend_close_failed",
                    {"backend": backend_key, "error": str(error)},
                )
            if getattr(executor, "cleanup_status", "clean") != "clean":
                backend_cleanup_status = "incomplete"
                evidence.record_event(
                    "backend_close_failed",
                    {"backend": backend_key, "error": "cleanup incomplete"},
                )

        evidence.record_event(
            "execution_finished",
            {"status": result.status, "value": result.value},
        )
        return result, None, backend_cleanup_status

    def _cleanup(self, workspace_root: Path, evidence: EvidenceWriter) -> str:
        try:
            shutil.rmtree(workspace_root)
        except OSError as error:
            evidence.record_event(
                "cleanup_failed",
                {"error": type(error).__name__, "message": str(error)},
            )
            return "incomplete"

        removed = not workspace_root.exists()
        evidence.record_event(
            "cleanup_finished",
            {"workspace_removed": removed},
        )
        return "clean" if removed else "incomplete"
