# Odessus Policy Completion, microVM Architecture, and Agentic Integration Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** Complete the Odessus MVP so a repository + task request flows end-to-end through the deterministic policy engine into a real Wasmtime or Firecracker backend with replayable evidence, and expose that pipeline as a stable JSON surface for coding-agent CLIs.

**Architecture:** The policy engine remains the product boundary (spec §Architecture). This plan adds: the `Executor` protocol contracts (spec §Domain contracts), real typed Tier-1 operations in the Wasmtime embedding, a session orchestrator that owns workspace/evidence/cleanup lifecycle, the four missing CLI commands, the env-gated Firecracker integration proof, and an agent-facing `odessus run` + `odessus schema task` JSON surface. Agents get no shell and no direct backend access; everything they trigger goes through `policy.decide()` and produces evidence.

**Tech Stack:** Python 3.11+, `wasmtime-py`, stdlib only otherwise (`unittest`, `argparse`, `json`, `socket`, `subprocess`). Package manager: `uv`.

**Spec:** `docs/superpowers/specs/2026-08-14-odessus-runtime-routing-design.md`

## Current state (verified 2026-08-25 — plan complete ✅)

All seven tasks in this plan are implemented, committed, and tested (108 passed, 2 skipped via `PYTHONPATH=server uv run --no-project --with pytest --with wasmtime python -m pytest server/odessus -q`; skips are the env-gated Firecracker integration tests on macOS):

- Models, deterministic policy engine (`tier0/tier1/tier2/blocked`, reasons, denials, approval gate).
- No-execution repository profiler; symlink-aware tree hashing; disposable workspace with path-escape rejection.
- Evidence writer (`events.jsonl` sequence + JSON artifacts).
- Installable packaging (`server/` layout, tracked `uv.lock`, `odessus` entry point).
- `Executor` protocol contracts (`ExecutionRequest/CapabilityReport/ExecutionResult`).
- Wasmtime embedding with fuel + input-size limits and bounded typed Tier-1 ops.
- Session orchestrator (`decision.json`/`result.json`, original-checkout recheck, cleanup-as-evidence, bounded concurrency via `ODESSUS_MAX_SESSIONS`).
- CLI: `profile`, `decide`, `wasm probe`, `microvm boot`, `microvm doctor`, plus agent-facing `run --json` / `--exec` and `schema task`.
- Fixture repositories/tasks; env-gated Firecracker integration test; `docs/agents.md` contract.

Delivered beyond this plan (see addendum spec `2026-08-24-container-tier-and-remote-firecracker-addendum.md`):

- Tier-2 backend selection across Docker and Firecracker; container executor with offline network and honest evidence; docker doctor.
- Guest command execution inside the Docker tier via the exec channel.
- Secrets: private local key-value store (`~/.odessus/secrets.env`), per-session container env injection, evidence redaction.

## Global Constraints

- Python `>=3.11`; runtime dependency limited to `wasmtime` (spec §Scope).
- Evidence serialized field names must remain stable for consumers (spec §Domain contracts).
- Never silently downgrade: unsupported backend ⇒ blocked result carrying the unavailable capability and the original policy decision (spec §Policy rules rule 6).
- Executors are advisory; only `policy.decide()` selects tiers/backends; escalation requires a fresh recorded decision (spec §Architecture).
- Original checkout unchanged after every session; all execution in a disposable session workspace (spec §Repository and workspace safety).
- On macOS / without `/dev/kvm`: doctor reports unavailable truthfully; boot exits blocked; a failed cleanup is itself evidence and marks the final result incomplete/blocked (spec §Runtime tiers, §Evidence format).
- Firecracker integration runs only when `ODESSUS_FIRECRACKER_BIN`, `ODESSUS_FIRECRACKER_KERNEL`, `ODESSUS_FIRECRACKER_ROOTFS` all point to valid assets on Linux with `/dev/kvm` rw (spec §Test strategy).
- No network device in the first microVM probe; guest vsock/command channel stays out of scope (spec §Out of scope, milestone five).
- Agent integration (user-directed extension beyond MVP spec): Odessus performs no LLM inference and holds no provider credentials; agent CLIs consume machine-readable JSON with fixed exit codes; every agent-triggered execution passes the same deterministic policy and evidence plane.
- Exit codes across the CLI: `0` success, `2` blocked/unavailable, `3` execution failed/internal error.
- Multi-agent concurrency guardrails (amendment, user-directed): sessions are isolated by construction (disposable workspace + per-session evidence), but (a) `SessionRunner` enforces a bounded concurrency semaphore (default `4`, override `ODESSUS_MAX_SESSIONS`) acquired before workspace creation — saturation returns a structured blocked result (`"session capacity reached"`), never a queue silently; (b) Firecracker boots use a per-session rootfs copy inside the session directory (the configured rootfs becomes a template, `cp` with size check against free disk) so two simultaneous VMs cannot write the same image.

---

### Task 1: Make the package installable (fix layout mismatch)

`pyproject.toml` declares a `src` layout and a `wasm/*.wat` package-data glob, but code lives at `server/odessus/`, there is no `__init__.py`, and `uv.lock` is untracked. Nothing currently installs; the `odessus` entry point cannot resolve.

**Files:**
- Create: `server/odessus/__init__.py`
- Modify: `pyproject.toml`
- Track: `uv.lock`

**Interfaces:**
- Produces: importable package `odessus` and working console script `odessus`; all later tasks rely on `uv run …` working from the repo root.

- [x] **Step 1: Write the failing check**

```bash
cd /Users/subham/Dev/Odessus && uv sync && uv run odessus --help
```

Expected: FAIL — setuptools finds no packages (`where = ["src"]` doesn't exist), entry point missing.

- [x] **Step 2: Fix packaging**

Create `server/odessus/__init__.py`:

```python
"""Odessus: policy-driven local repository execution harness."""
```

Edit `pyproject.toml` — point discovery at the real layout and drop the not-yet-existing wasm asset glob (restored by a later compiled-worker task):

```toml
[tool.setuptools.packages.find]
where = ["server"]
```

Delete these two lines:

```toml
[tool.setuptools.package-data]
odessus = ["wasm/*.wat"]
```

- [x] **Step 3: Verify**

```bash
cd /Users/subham/Dev/Odessus && uv sync && uv run odessus --help && uv run python -m pytest server/odessus -q
```

Expected: help text printed; **34 passed** (installed package now satisfies `import odessus`; no `PYTHONPATH` needed).

- [x] **Step 4: Commit**

```bash
git add pyproject.toml uv.lock server/odessus/__init__.py
git commit -m "fix: align packaging with server/ layout and track uv.lock"
```

---

### Task 2: Executor boundary contracts

Add the spec's executor boundary types to `models.py` so executors and the orchestrator share exact shapes (spec §Domain contracts).

**Files:**
- Modify: `server/odessus/models.py`
- Test: `tests/unit/test_models.py`

**Interfaces:**
- Produces (consumed by Tasks 3–5, 7):

```python
class OperationKind(StrEnum):
    INSPECT_FILE = "inspect_file"

@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    operation: OperationKind
    relative_path: str

@dataclass(frozen=True, slots=True)
class CapabilityReport:          # can_run() output, advisory only
    supported: bool
    reasons: tuple[str, ...] = ()

@dataclass(frozen=True, slots=True)
class ExecutionResult:
    status: str                  # "succeeded" | "failed" | "blocked"
    value: int | str | None = None
    error: str | None = None

class Executor(Protocol):
    def can_run(self, request: ExecutionRequest) -> CapabilityReport: ...
    def execute(self, request: ExecutionRequest,
                evidence: EvidenceWriter | None = None) -> ExecutionResult: ...
```

- [x] **Step 1: Write the failing test** (append to `test_models.py`)

```python
def test_execution_request_defaults():
    request = ExecutionRequest(
        operation=OperationKind.INSPECT_FILE,
        relative_path="src/app.py",
    )
    self.assertEqual(request.operation.value, "inspect_file")

def test_capability_report_unsupported_reasons():
    report = CapabilityReport(supported=False, reasons=("op not granted",))
    self.assertFalse(report.supported)
    self.assertEqual(report.reasons, ("op not granted",))

def test_execution_result_statuses():
    ok = ExecutionResult(status="succeeded", value=7)
    self.assertEqual(ok.status, "succeeded")
    self.assertEqual(ok.value, 7)
```

Import additions at top: `OperationKind, ExecutionRequest, CapabilityReport, ExecutionResult` from `odessus.models`.

- [x] **Step 2: Run to verify failure** — `uv run python -m pytest tests/unit/test_models.py -q` → FAIL (`ImportError`).

- [x] **Step 3: Minimal implementation** — append the block from **Interfaces** to `models.py` (add `Protocol` to the `typing` import; `OperationKind` next to the other `StrEnum`s; frozen dataclasses use the existing style).

- [x] **Step 4: Verify** — `uv run python -m pytest tests/unit/test_models.py -q` → PASS.

- [x] **Step 5: Commit** — `git commit -m "feat: executor boundary contracts per spec"`

---

### Task 3: Real Tier-1 Wasmtime operation — bounded `inspect_file`

Replace the demo-only surface with one spec-shaped typed operation: bounded file read **through** WASM linear memory, summed inside the sandbox and cross-checked host-side (deterministic, fuel-bounded, path-scoped). Search/JSON-patch ops need a compiled worker and stay deferred (spec risk: "Wasmtime worker maturity").

**Files:**
- Modify: `server/odessus/wasmtime_executor.py`
- Test: `tests/unit/test_wasmtime_executor.py`

**Interfaces:**
- Consumes: `ExecutionRequest/ExecutionResult/CapabilityReport` (Task 2), `resolve_workspace_path`, `EvidenceWriter`.
- Produces: `WasmtimeExecutor.can_run(request) -> CapabilityReport`; `WasmtimeExecutor.execute(request, evidence=None) -> ExecutionResult`. `INSPECT_FILE` succeeds with `value = <sha256-of-content-prefix>` when wasm-computed byte-sum equals host-side sum over the bounded prefix; `value` carries `"sha256:<hex>"`.

- [x] **Step 1: Write the failing tests**

```python
def make_executor(tmp_root):
    (tmp_root / "data.txt").write_text("odessus", encoding="utf-8")
    return WasmtimeExecutor(tmp_root)

class InspectFileTests(unittest.TestCase):
    def test_can_run_supports_inspect_file(self):
        ex, tmp = ...  # make_executor(tempfile.TemporaryDirectory() dir)
        report = ex.can_run(ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt"))
        self.assertTrue(report.supported)

    def test_can_run_rejects_unknown_operation(self):
        ...
        report = ex.can_run(ExecutionRequest(OperationKind.INSPECT_FILE, "../escape.txt"))
        self.assertFalse(report.supported)          # traversal refused, advisory

    def test_execute_returns_checksum(self):
        ...
        result = ex.execute(ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt"))
        self.assertEqual(result.status, "succeeded")
        sha = hashlib.sha256(b"odessus").hexdigest()
        self.assertEqual(result.value, f"sha256:{sha}")

    def test_execute_blocks_on_missing_file(self):
        ...
        result = ex.execute(ExecutionRequest(OperationKind.INSPECT_FILE, "nope.txt"))
        self.assertEqual(result.status, "blocked")
        self.assertIn("not found", result.error)

    def test_fuel_exhaustion_fails_without_traceback(self):
        ex = WasmtimeExecutor(tmp, fuel=10)
        result = ex.execute(ExecutionRequest(OperationKind.INSPECT_FILE, "data.txt"))
        self.assertEqual(result.status, "failed")
        self.assertIn("fuel", result.error.lower())
```

- [x] **Step 2: Run to verify failure** — expected `AttributeError: can_run`.

- [x] **Step 3: Implement.** Replace `FILE_SIZE_MODULE` with:

```python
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
                (br $scan))))
)
"""
```

Rework `WasmtimeExecutor` around `execute()`:

```python
def can_run(self, request):
    if request.operation != OperationKind.INSPECT_FILE:
        return CapabilityReport(False, (f"unsupported operation: {request.operation}",))
    try:
        path = resolve_workspace_path(self.workspace_root, request.relative_path)
    except WorkspacePathError:
        return CapabilityReport(False, ("path escapes workspace",))
    if not path.is_file():
        return CapabilityReport(False, (f"file not found: {request.relative_path}",))
    if path.stat().st_size > self.max_file_bytes:
        return CapabilityReport(False, ("file exceeds Wasmtime input limit",))
    return CapabilityReport(True, ())

def execute(self, request, evidence=None):
    report = self.can_run(request)
    if not report.supported:
        return ExecutionResult("blocked", error="; ".join(report.reasons))
    path = resolve_workspace_path(self.workspace_root, request.relative_path)
    content = path.read_bytes()
    store = Store(self.engine)
    store.set_fuel(self.fuel)
    instance = Linker(self.engine).instantiate(
        store, Module(self.engine, SANDBOX_MODULE))
    memory = instance.exports(store)["memory"]
    try:
        memory.write(store, content, 0)
        wasm_sum = int(instance.exports(store)["sum_range"](
            store, 0, len(content)))
        store.consume_fuel(...)   # optional probe; see note
    except Trap as trap:
        self._event(evidence, "wasmtime_failed", {"error": str(trap)})
        return ExecutionResult("failed", error=f"wasm trap: {trap}")
    host_sum = sum(content)
    if wasm_sum != host_sum:
        return ExecutionResult("failed",
            error=f"sandbox mismatch: wasm={wasm_sum} host={host_sum}")
    digest = hashlib.sha256(content).hexdigest()
    self._event(evidence, "wasmtime_finished",
                {"operation": "inspect_file", "sha256": digest})
    return ExecutionResult("succeeded", value=f"sha256:{digest}")
```

Notes: import `hashlib`, `Trap` from `wasmtime`, the Task-2 model types; keep the constructor (limits, engine, fuel) unchanged; delete `read_file_size` and its old test; `_event` wraps the existing `evidence.record_event` None-guard. Fuel: with `consume_fuel=True`, exhaustion raises `Trap` of kind out-of-fuel — assert message mentions fuel rather than calling `consume_fuel` manually.

- [x] **Step 4: Verify** — `uv run python -m pytest tests/unit/test_wasmtime_executor.py tests/unit/test_wasmtime.py -q` → PASS (update/remove stale `read_file_size` tests in both files).

- [x] **Step 5: Commit** — `git commit -m "feat: bounded inspect_file Tier-1 op through wasm memory"`

---

### Task 4: Session orchestrator (end-to-end lifecycle owner)

New service tying workspace → policy → executor → evidence → cleanup (spec §Repository and workspace safety, §Evidence format). This becomes the only component the CLI and agents call.

**Files:**
- Create: `server/odessus/session.py`
- Test: `tests/unit/test_session.py`

**Interfaces:**
- Consumes: `create_workspace/hash_tree` (workspace.py), `profile_repository` (profile.py), `decide` (policy.py), `EvidenceWriter`, `Executor` mapping keyed by `BackendKind.value` (`{"host": …, "wasmtime": …}`; firecracker wired in Task 6).
- Produces:

```python
@dataclass(frozen=True, slots=True)
class SessionOutcome:
    session_id: str
    decision: PolicyDecision
    result: ExecutionResult
    original_unchanged: bool
    cleanup_status: str            # "clean" | "incomplete"
    session_directory: Path

class SessionRunner:
    def __init__(self, *,
                 sessions_root: Path | None = None,
                 executors: Mapping[str, Executor],
                 approval_granted: bool = False) -> None: ...
    def run(self, repository: Path,
            requirements: TaskRequirements, *,
            metadata_only: bool = False) -> SessionOutcome: ...
```

Behavior contract: `uuid4().hex` session id; directory `<sessions_root>/<id>` holding `workspace/`, `events.jsonl`, `decision.json`, `result.json`; event order `session_created → backend_started → execution_finished → cleanup_finished`; after run, re-hash source root and compare with snapshot hash; if the selected backend has no executor or its `can_run` refuses, emit a fresh **BLOCKED** decision (rule 6 — record, don't downgrade); cleanup failure sets `cleanup_status="incomplete"` and forces `result.status="blocked"`.

- [x] **Step 1: Write the failing tests** (use a `FakeExecutor` recording calls and returning canned `CapabilityReport/ExecutionResult`; tempdir repositories built inline like Task 3)

Key cases:

```python
def test_tier1_happy_path_evidence_and_cleanup(self):
    runner = SessionRunner(sessions_root=tmp, executors={"wasmtime": fake})
    outcome = runner.run(repo, TaskRequirements())
    self.assertEqual(outcome.decision.selected_tier, ExecutionTier.TIER1)
    self.assertEqual(outcome.result.status, "succeeded")
    self.assertTrue(outcome.original_unchanged)
    self.assertEqual(outcome.cleanup_status, "clean")
    decision = json.loads((outcome.session_directory / "decision.json").read_text())
    self.assertEqual(decision["selected_tier"], "tier1")
    result_doc = json.loads((outcome.session_directory / "result.json").read_text())
    self.assertEqual(result_doc["exit_status"], "succeeded")

def test_missing_executor_is_blocked_not_downgraded(self):
    runner = SessionRunner(executors={})           # tier2 requested, none provided
    outcome = runner.run(repo, TaskRequirements(shell=True))
    self.assertEqual(outcome.decision.selected_tier, ExecutionTier.BLOCKED)
    self.assertIn("backend unavailable", " ".join(outcome.decision.reasons))

def test_executor_refusal_records_new_blocked_decision(self):
    fake.can_run → CapabilityReport(False, ("file exceeds Wasmtime input limit",))
    → outcome.result.status == "blocked"; decision.json still records original tier1
      plus a second decision event documenting the refusal

def test_source_mutation_detected(self):
    mutate repo inside FakeExecutor.execute → outcome.original_unchanged is False

def test_cleanup_failure_marks_incomplete(self):
    monkeypatch snapshot.cleanup to raise → cleanup_status == "incomplete",
    result.status == "blocked", event "cleanup_failed" present
```

- [x] **Step 2: Run to verify failure** — `ModuleNotFoundError: odessus.session`.

- [x] **Step 3: Implement `SessionRunner.run`** following the behavior contract above; serialize `decision.json` via `EvidenceWriter.write_json` using the existing `_json_default` enum/dataclass handling; `result.json` mirrors spec fields (`exit_status`, `artifacts`, `cleanup_status`, hashes).

- [x] **Step 4: Verify** — `uv run python -m pytest tests/unit/test_session.py -q` → PASS; full suite green.

- [x] **Step 5: Commit** — `git commit -m "feat: session orchestrator owning policy, evidence, cleanup"`

---

### Task 5: Fixture repository + CLI `profile`, `decide`, `wasm probe`

Complete the CLI surface except microVM boot (spec §CLI surface). CLI stays a thin adapter over services; human-readable by default, `--json` mode throughout.

**Files:**
- Create: `tests/fixtures/demo_repo/package.json` (with `"sharp"` dependency and `"test": "vitest"` script), `tests/fixtures/demo_repo/src/app.py`, `tests/fixtures/demo_repo/config/settings.json`
- Create: `server/odessus/tasks.py` (task-file loading/validation)
- Modify: `server/odessus/cli.py`
- Test: `tests/unit/test_tasks.py`, extend `tests/unit/test_cli.py`

**Interfaces:**
- Consumes: `profile_repository`, `decide`, `SessionRunner` + `WasmtimeExecutor`, `EvidenceWriter`.
- Produces: `load_task(path: Path) -> TaskRequirements` raising `TaskValidationError(ValueError)` listing unknown keys / bad enum values; CLI commands:

```text
odessus profile <repository> [--json]
odessus decide --repository <r> --task <task.json> [--json] [--metadata-only] [--approve-high]
odessus wasm probe --repository <r> --task <task.json> [--json]
```

`wasm probe` runs `SessionRunner` with only `{"wasmtime": WasmtimeExecutor(workspace)}`; exit code follows the Global Constraints mapping.

- [x] **Step 1: Write the failing tests**

```python
# test_tasks.py
def test_load_task_parses_enums_and_defaults():
    task = load_task(Path("tests/fixtures/tasks/read_only.json"))
    self.assertEqual(task.filesystem, FileSystemAccess.READ_ONLY)

def test_load_task_rejects_unknown_key_with_named_error():
    with self.assertRaises(TaskValidationError) as ctx:
        load_task(Path("tests/fixtures/tasks/unknown_key.json"))
    self.assertIn("unsupported_keys", str(ctx.exception))

# test_cli.py
def test_profile_json_matches_fixture_signals(self):
    out = run_cli(["profile", str(DEMO_REPO), "--json"])
    doc = json.loads(out)
    self.assertIn("javascript", doc["languages"])
    self.assertTrue(doc["native_dependencies"])

def test_decide_native_test_task_selects_tier2(self):
    out = run_cli(["decide", "--repository", str(DEMO_REPO),
                   "--task", str(TASK_NATIVE_TEST), "--json"])
    self.assertEqual(json.loads(out)["selected_tier"], "tier2")

def test_probe_read_only_task_succeeds_with_checksum(self):
    out = run_cli(["wasm", "probe", "--repository", str(DEMO_REPO),
                   "--task", str(TASK_READ_ONLY), "--json"])
    doc = json.loads(out)
    self.assertEqual(doc["result"]["status"], "succeeded")
    self.assertTrue(doc["result"]["value"].startswith("sha256:"))
```

Fixture task files under `tests/fixtures/tasks/`: `read_only.json` (`{"filesystem":"read_only","network":"none"}`), `native_test.json` (`{"filesystem":"scoped_write","network":"allowlisted","native_processes":true,"shell":true,"package_install":true}`), `unknown_key.json`.

- [x] **Step 2: Run to verify failures** — parser errors for unknown subcommands; `ModuleNotFoundError: odessus.tasks`.

- [x] **Step 3: Implement** `tasks.py` (whitelist = the ten `TaskRequirements` fields; parse `FileSystemAccess/NetworkAccess/Sensitivity` by `.value`; ints coerced then `requirements.validate()` called inside `decide`) and the three subparsers delegating to services; reuse the existing doctor handler's human/JSON printing pattern.

- [x] **Step 4: Verify** — targeted files PASS; full suite PASS.

- [x] **Step 5: Commit** — `git commit -m "feat(cli): profile, decide, and wasm probe with fixtures"`

---

### Task 6: microVM boot command + env-gated integration test

**Files:**
- Modify: `server/odessus/cli.py` (add `odessus microvm boot`)
- Create: `tests/integration/test_firecracker_integration.py`
- Reuses: `doctor`, `FirecrackerExecutor`, `EvidenceWriter`

**Interfaces:**
- Produces: `odessus microvm boot [--sessions-root <dir>] [--json]` reading `ODESSUS_FIRECRACKER_BIN/KERNEL/ROOTFS` from the environment (exact names from spec §Test strategy). Behavior: missing env or failed doctor → structured `unavailable` output, exit `2`, **never** a host-subprocess fallback; healthy path starts the VM, records `microvm_starting/started` events plus readiness timing, stops cleanly, writes `result.json` under `.odessus/sessions/<id>/`.

- [x] **Step 1: Write the failing tests**

```python
class MicrovmBootCliTests(unittest.TestCase):
    def test_boot_without_assets_is_blocked_exit_two(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            code, out = run_cli_capturing(["microvm", "boot", "--json"])
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["isolation_mode"], "unavailable")

    def test_boot_blocked_when_doctor_reports_issues(self):
        env = {k: "/nonexistent/" + k for k in REQUIRED_ENV}
        ... exit code 2, issues list non-empty ...

@unittest.skipUnless(all(os.environ.get(k) for k in REQUIRED_ENV),
                     "opt-in: set ODESSUS_FIRECRACKER_BIN/_KERNEL/_ROOTFS")
class FirecrackerIntegrationTests(unittest.TestCase):
    def test_boot_and_shutdown_lifecycle(self):
        # Linux/KVM asserted inside: if platform != Linux or /dev/kvm not rw,
        # assert doctor().available is False (truthful), not a pass/fake
        ... start → assert result.started and socket exists →
            elapsed > 0 recorded in events → stop → process exited ...
```

- [x] **Step 2: Run to verify failure** — `microvm boot` unrecognized.

- [x] **Step 3: Implement** the boot subparser: resolve env paths → `FirecrackerConfig` → `doctor` → on issues print/print-JSON `{"isolation_mode": "unavailable", "issues": [...]}` exit 2 → else `FirecrackerExecutor(config, session_dir)` with `evidence=EvidenceWriter(session_dir)`, time `start()`, always `stop()` in `finally`, write `result.json`, print summary/JSON, exit `0`.

- [x] **Step 4: Verify** — `uv run python -m pytest tests/unit/test_microvm.py tests/unit/test_firecracker_executor.py tests/integration/test_firecracker_integration.py -q` → PASS (integration tests skip with explanation on this Mac; doctor-based cases run).

- [x] **Step 5: Commit** — `git commit -m "feat(cli): microvm boot with opt-in Firecracker integration proof"`

---

### Task 7: Agentic integration surface — `odessus run` + `odessus schema task`

The user-directed milestone extending the approved MVP spec: any coding-agent CLI (Codex/Claude/OpenCode) drives Odessus through two stable commands. Hard boundaries: no SDK, no credentials, no model calls inside Odessus; agents submit declarative task JSON; every run passes `policy.decide()` and emits evidence. Machine contract: stdout carries exactly one JSON object in `--json` mode; stderr carries diagnostics; exit codes per Global Constraints.

**Files:**
- Modify: `server/odessus/cli.py` (add `run`, `schema`)
- Create: `server/odessus/agent_schema.py` (static task-request JSON Schema string)
- Create: `docs/agents.md` (integration contract for agent authors)
- Test: extend `tests/unit/test_cli.py`

**Interfaces:**
- Produces:

```text
odessus run --repository <r> --task <task.json> [--json] [--approve-high] [--sessions-root <dir>]
odessus schema task
```

`run` response shape (field names stable):

```json
{
  "session_id": "…",
  "decision": {"selected_tier": "tier1", "selected_backend": "wasmtime",
                "reasons": ["…"], "denied_capabilities": [], "approval_required": false},
  "result": {"status": "succeeded", "value": "sha256:…", "error": null},
  "original_unchanged": true,
  "cleanup_status": "clean",
  "evidence": {"session_directory": "…", "decision": "…/decision.json",
               "events": "…/events.jsonl", "result": "…/result.json"}
}
```

Malformed task file ⇒ HTTP-like structured body `{"error": {"code": "invalid_task", "details": ["unsupported_keys: …"]}}` on stdout, exit `3` — never a traceback.

- [x] **Step 1: Write the failing tests**

```python
def test_run_read_only_task_end_to_end(self):
    code, out = run_cli_capturing(["run", "--repository", str(DEMO_REPO),
                                   "--task", str(TASK_READ_ONLY), "--json"])
    self.assertEqual(code, 0)
    doc = json.loads(out)
    self.assertEqual(doc["decision"]["selected_tier"], "tier1")
    self.assertTrue(doc["original_unchanged"])

def test_run_agent_cli_request_is_blocked_exit_two(self):
    task with {"agent_cli": true} → exit 2, decision tier tier2, backend firecracker,
    and because no firecracker executor is registered in this environment the
    result status is "blocked" with "backend unavailable" (rule 6 visible to agents)

def test_run_invalid_task_structured_error_no_traceback(self):
    exit 3, json.loads(out)["error"]["code"] == "invalid_task"

def test_schema_task_prints_parseable_schema(self):
    schema = json.loads(run_cli_output(["schema", "task"]))
    self.assertIn(schema["properties"]["filesystem"]["enum"][0], "read_only")
```

- [x] **Step 2: Run to verify failure** — unknown subcommands.

- [x] **Step 3: Implement.** `run` wraps `SessionRunner` with registered executors `{"host": MetadataExecutor(), "wasmtime": WasmtimeExecutor(workspace)}` (introduce a tiny `MetadataExecutor` returning succeeded-with-nothing for tier0 so tier0 requests flow end-to-end); `schema` prints the static schema document; write `docs/agents.md` documenting the contract, exit codes, and the explicit statement that Odessus executes policy decisions, never agent intent.

- [x] **Step 4: Verify** — full suite: `uv run python -m pytest server/odessus -q` → PASS; manual smoke:

```bash
echo '{"filesystem":"read_only","network":"none"}' > /tmp/task.json
uv run odessus run --repository tests/fixtures/demo_repo --task /tmp/task.json --json
```

Expected: exit 0, tier1/wasmtime decision, sha256 value, clean cleanup.

- [x] **Step 5: Commit** — `git commit -m "feat(agent): stable JSON run surface and task schema"`

---

## Deferred beyond this plan (recorded, not forgotten)

- **JSON parse/patch Tier-1 ops + search:** require a compiled worker (e.g., Rust→WASM) instead of hand-written WAT; spec risk section anticipates this maturation step.
- **Guest command channel (spec milestone five):** vsock guest-agent transport, artifact exchange, in-VM test/build runs — separate design per spec.
- **`server/cmd/api/main.go` + `go.mod`:** empty placeholder for a future Go service; untouched here. Decide keep-vs-remove separately.
- **Workspace hygiene:** stray root `venv/` duplicates `.venv/`; candidate for removal in a standalone cleanup commit.

## Self-review notes

- Spec coverage: policy rules 1–6 → Tasks 2/4 (rule 6 enforced twice: missing executor and `can_run` refusal); evidence format → Task 4; CLI surface → Tasks 5/6/7; test strategy fixtures → Task 5; env-gated Firecracker test with truthful unavailable states → Task 6; macOS truthfulness preserved (existing doctor untouched).
- Type consistency: `OperationKind/ExecutionRequest/CapabilityReport/ExecutionResult` defined once (Task 2) and reused verbatim in 3/4/5/7; `SessionRunner.run` signature identical in 4/5/7; exit-code mapping stated once globally.
- Placeholders: none — every code step shows concrete code or exact fixtures; test snippets mark setup ellipses only where Task 3's shared `make_executor` helper applies and its construction is shown.

---

## Follow-on MVP: Trusted-host TUI control plane (2026-08-27)

The seven-task execution-plane plan above is complete. The next approved MVP
is deliberately a separate phase, not an implicit Firecracker continuation:

- **Spec:** `docs/superpowers/specs/2026-08-27-trusted-host-control-plane-mvp.md`
- **Implementation phase:** `docs/superpowers/phases/2026-08-27-phase-1-trusted-host-tui-mvp.md`
- **Deferred-work ledger:** `docs/superpowers/roadmap.md`

Phase 1 delivers a macOS OpenTUI TUI over PostgreSQL+pgvector with
operator-governed approvals, local agent-CLI profiles, scoped extension
manifests, real bounded Wasmtime work, real offline Docker work from
explicitly materialized digest-pinned images, and explicitly non-isolated
trusted-host sessions. It does not claim Firecracker isolation, inject stored
secrets into host sessions, automate provider account authentication, or treat
Docker bridge networking as an allowlist. Firecracker remains deferred until a
KVM-capable user-owned laptop is available.

Do not append Phase 1 work to the completed tasks above. Implement the phase
milestones in their recorded order and update the roadmap whenever scope is
deferred or newly discovered.
