from __future__ import annotations

from pathlib import Path

from wasmtime import (
    Config,
    Engine,
    FuncType,
    Instance,
    Linker,
    Module,
    Store,
    ValType,
)

from odessus.evidence import EvidenceWriter

from odessus.workspace import resolve_workspace_path


FILE_SIZE_MODULE = """
(module
    (import "odessus" "file_size"
        (func $file_size (result i64))
    )

    (func (export "run") (result i64)
        call $file_size
    )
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

    def read_file_size(
        self,
        relative_path: str,
        *,
        evidence: EvidenceWriter | None = None,
    ) -> int:
        if evidence is not None:
            evidence.record_event(
                "wasmtime_started",
                {
                    "operation": "read_file_size",
                    "path": relative_path,
                },
            )

        try:
            path = resolve_workspace_path(
                self.workspace_root,
                relative_path,
            )

            if not path.is_file():
                raise FileNotFoundError(path)

            file_size = path.stat().st_size

            if file_size > self.max_file_bytes:
                raise ValueError(
                    "file exceeds Wasmtime input limit"
                )

            store = Store(self.engine)
            store.set_fuel(self.fuel)

            module = Module(self.engine, FILE_SIZE_MODULE)
            linker = Linker(self.engine)

            linker.define_func(
                "odessus",
                "file_size",
                FuncType([], [ValType.i64()]),
                lambda: file_size,
            )

            instance = linker.instantiate(store, module)
            run = instance.exports(store)["run"]
            result = int(run(store))

        except Exception as error:
            if evidence is not None:
                evidence.record_event(
                    "wasmtime_failed",
                    {
                        "error": type(error).__name__,
                        "message": str(error),
                    },
                )
            raise

        if evidence is not None:
            evidence.record_event(
                "wasmtime_finished",
                {
                    "operation": "read_file_size",
                    "result": result,
                },
            )

        return result
