import tempfile
import unittest
from pathlib import Path
from uuid import UUID

from odessus.evidence import EvidenceWriter
from odessus.host_process import HostProcessResult
from odessus.models import (
    AgentCliProfile,
    AgentProfileReadiness,
    ExecutionRequest,
    OperationKind,
)
from odessus.trusted_host_executor import TrustedHostExecutor


class _Supervisor:
    def __init__(self):
        self.calls = []

    def run(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        return HostProcessResult(
            status="completed",
            process_id=123,
            exit_code=0,
            stdout="done\n",
            stderr="",
            output_truncated=False,
        )


class TrustedHostExecutorTests(unittest.TestCase):
    def test_executes_connected_profile_template_and_records_truthful_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            supervisor = _Supervisor()
            profile = AgentCliProfile(
                id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
                display_name="Fixture Agent",
                executable=Path("/opt/tools/agent"),
                version_argv=("--version",),
                launch_argv_template=("--prompt", "{prompt}", "--workspace", "{workspace}"),
                readiness=AgentProfileReadiness.CONNECTED,
            )
            evidence = EvidenceWriter(workspace / "evidence")
            executor = TrustedHostExecutor(
                profile=profile,
                workspace=workspace,
                prompt="Finish the fixture.",
                supervisor=supervisor,
            )

            result = executor.execute(
                ExecutionRequest(OperationKind.RUN_COMMAND, ""), evidence=evidence
            )

            self.assertEqual(result.status, "succeeded")
            argv, kwargs = supervisor.calls[0]
            self.assertEqual(argv[0], "/opt/tools/agent")
            self.assertIn("Finish the fixture.", argv)
            self.assertEqual(kwargs["cwd"], workspace)
            events = evidence.events_path.read_text(encoding="utf-8")
            self.assertIn('"isolation_mode": "trusted_host"', events)
            self.assertIn('"network_enforcement": "none"', events)

    def test_refuses_unconnected_profile_before_process_creation(self):
        supervisor = _Supervisor()
        profile = AgentCliProfile(
            id=UUID("15c2c7ef-17b3-4e3c-86fd-50dfef0ae2a6"),
            display_name="Fixture",
            executable=Path("/opt/tools/agent"),
            version_argv=("--version",),
            launch_argv_template=("{prompt}",),
        )
        executor = TrustedHostExecutor(
            profile=profile,
            workspace=Path("/tmp"),
            prompt="work",
            supervisor=supervisor,
        )

        report = executor.can_run(ExecutionRequest(OperationKind.RUN_COMMAND, ""))

        self.assertFalse(report.supported)
        self.assertEqual(supervisor.calls, [])


if __name__ == "__main__":
    unittest.main()
