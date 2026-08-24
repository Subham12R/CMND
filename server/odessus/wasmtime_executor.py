from __future__ import annotations

import hashlib
from pathlib import Path

from wasmtime import (
    Config,
    Engine,
    Linker,
    Module,
    Store,
    Trap,
)

from odessus.evidence import EvidenceWriter
from odessus.models import (
    CapabilityReport,
    ExecutionRequest,
    ExecutionResult,
    OperationKind,
)
from odessus.workspace import WorkspacePathError, resolve_workspace_path


SANDBOX_MODULE = """
(module
    (memory (export "memory") 16)
    (func (export "sum_range") (param $start i32) (param $len i32) (result i64)
        (local $end i32) (local $acc i64)
        (local.set $end (i32.add (local.get $start) (local.get $len)))
        (block $done
            (loop $scan
                (br_if $done (i32.ge_u (local.get $start) (local.get $end)))
                (local.set $acc
                    (i64.add (local.get $acc)
                        (i64.extend_i32_u (i32.load8_u (local.get $start)))))
                (local.set $start (i32.add (local.get $start) (i32.const 1)))
                (br $scan)))
        (local.get $acc))
)
"""


class WasmtimeExecutor:
    def __init__(
        self,
        workspace_root: Path,
        *,
        max_file_bytes: int = 1_048_576,
        fuel: int = 10_000,
    ) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.max_file_bytes = max_file_bytes

        if not self.workspace_root.is_dir():
            raise NotADirectoryError(self.workspace_root)

        if self.max_file_bytes <= 0:
            raise ValueError("max_file_bytes must be positive")

        if fuel <= 0:
            raise ValueError("fuel must be positive")

        self.fuel = fuel

        config = Config()
        config.consume_fuel = True
        self.engine = Engine(config)

    def _event(
        self,
        evidence: EvidenceWriter | None,
        kind: str,
        payload: dict[str, object],
    ) -> None:
        if evidence is not None:
            evidence.record_event(kind, payload)

    def can_run(self, request: ExecutionRequest) -> CapabilityReport:
        if request.operation != OperationKind.INSPECT_FILE:
            return CapabilityReport(
                False,
                (f"unsupported operation: {request.operation}",),
            )

        try:
            path = resolve_workspace_path(
                self.workspace_root,
                request.relative_path,
            )
        except WorkspacePathError:
            return CapabilityReport(False, ("path escapes workspace",))

        if not path.is_file():
            return CapabilityReport(
                False,
                (f"file not found: {request.relative_path}",),
            )

        if path.stat().st_size > self.max_file_bytes:
            return CapabilityReport(
                False,
                ("file exceeds Wasmtime input limit",),
            )

        return CapabilityReport(True, ())

    def execute(
        self,
        request: ExecutionRequest,
        evidence: EvidenceWriter | None = None,
    ) -> ExecutionResult:
        report = self.can_run(request)

        if not report.supported:
            return ExecutionResult(
                "blocked",
                error="; ".join(report.reasons),
            )

        self._event(
            evidence,
            "wasmtime_started",
            {
                "operation": request.operation.value,
                "path": request.relative_path,
            },
        )

        path = resolve_workspace_path(self.workspace_root, request.relative_path)
        content = path.read_bytes()

        store = Store(self.engine)
        store.set_fuel(self.fuel)

        try:
            instance = Linker(self.engine).instantiate(
                store,
                Module(self.engine, SANDBOX_MODULE),
            )
            exports = instance.exports(store)
            exports["memory"].write(store, content, 0)
            wasm_sum = int(exports["sum_range"](store, 0, len(content)))
        except Trap as error:
            self._event(
                evidence,
                "wasmtime_failed",
                {"error": "trap", "message": str(error)},
            )
            return ExecutionResult("failed", error=f"wasm trap: {error}")
        except Exception as error:  # bounded degraded state, never a crash
            self._event(
                evidence,
                "wasmtime_failed",
                {"error": type(error).__name__, "message": str(error)},
            )
            return ExecutionResult("failed", error=f"sandbox error: {error}")

        host_sum = sum(content)
        if wasm_sum != host_sum:
            detail = f"sandbox mismatch: wasm={wasm_sum} host={host_sum}"
            self._event(evidence, "wasmtime_failed", {"error": detail})
            return ExecutionResult("failed", error=detail)

        digest = hashlib.sha256(content).hexdigest()
        self._event(
            evidence,
            "wasmtime_finished",
            {
                "operation": request.operation.value,
                "sha256": digest,
            },
        )
        return ExecutionResult("succeeded", value=f"sha256:{digest}")
