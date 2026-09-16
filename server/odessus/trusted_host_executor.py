from __future__ import annotations

from pathlib import Path

from odessus.host_process import HostProcessSupervisor
from odessus.models import (
    AgentCliProfile,
    AgentProfileReadiness,
    CapabilityReport,
    ExecutionRequest,
    ExecutionResult,
    OperationKind,
)
from odessus.profiles import ProfileService


class TrustedHostExecutor:
    """Explicitly non-isolated adapter for one connected local agent CLI."""

    def __init__(
        self,
        *,
        profile: AgentCliProfile,
        workspace: Path,
        prompt: str,
        timeout_seconds: float = 1800.0,
        supervisor: HostProcessSupervisor | None = None,
    ) -> None:
        self.profile = profile
        self.workspace = workspace.expanduser().resolve()
        self.prompt = prompt
        self.timeout_seconds = timeout_seconds
        self.supervisor = supervisor or HostProcessSupervisor()

    def can_run(self, request: ExecutionRequest) -> CapabilityReport:
        reasons: list[str] = []
        if request.operation != OperationKind.RUN_COMMAND:
            reasons.append("trusted-host agent profiles only support agent launches")
        if self.profile.readiness != AgentProfileReadiness.CONNECTED:
            reasons.append("agent profile is not connected")
        if not self.workspace.is_dir():
            reasons.append("trusted-host workspace is unavailable")
        if not self.prompt.strip():
            reasons.append("trusted-host prompt is blank")
        return CapabilityReport(not reasons, tuple(reasons))

    def execute(self, request: ExecutionRequest, evidence=None) -> ExecutionResult:
        report = self.can_run(request)
        if not report.supported:
            return ExecutionResult("blocked", error="; ".join(report.reasons))

        argv = ProfileService.render_launch_argv(
            self.profile,
            prompt=self.prompt,
            workspace=self.workspace,
        )
        if evidence is not None:
            evidence.record_event(
                "trusted_host_confirmed",
                {
                    "execution_mode": "trusted_host",
                    "isolation_mode": "trusted_host",
                    "network_enforcement": "none",
                    "profile_id": str(self.profile.id),
                },
            )

        outcome = self.supervisor.run(
            argv,
            cwd=self.workspace,
            timeout_seconds=self.timeout_seconds,
        )
        if evidence is not None:
            evidence.write_text_file("stdout.txt", outcome.stdout)
            evidence.write_text_file("stderr.txt", outcome.stderr)
            evidence.record_event(
                "process_finished",
                {
                    "process_id": outcome.process_id,
                    "status": outcome.status,
                    "exit_code": outcome.exit_code,
                    "output_truncated": outcome.output_truncated,
                },
            )

        if outcome.status == "completed":
            return ExecutionResult("succeeded", value=str(outcome.process_id))
        return ExecutionResult(
            "failed",
            value=str(outcome.exit_code) if outcome.exit_code is not None else None,
            error=outcome.reason or f"trusted-host process {outcome.status}",
        )
