"""Pure command decisions: (current projections, command) -> events, projections, effects.

Decisions perform no I/O. The command bus commits their output atomically,
and the effect worker performs side effects afterwards, feeding results back
through internal commands. Projection documents follow ``contracts/domain``.
"""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Protocol

from odessus.daemon.store import NewEffect, NewEvent


PROJECT_NAMESPACE = uuid.UUID("6f1d8a3e-2c4b-4c8e-9a51-6d2f0e7b9c13")
ACTIVE_RUN_STATES = frozenset({"queued", "starting", "running", "waiting"})
TERMINAL_RUN_STATES = frozenset({"completed", "interrupted", "failed", "cancelled"})
EXECUTION_TARGETS = frozenset({"seatbelt", "seatbelt_strict", "trusted_host"})
PERMISSION_MODES = frozenset({"supervised", "auto_accept_edits", "auto", "full_access"})
DRIVERS = frozenset({"claude", "codex", "agy", "pi", "opencode", "gemini", "cursor_agent", "custom"})
MAX_GOAL_CHARS = 20_000
MAX_MESSAGE_CHARS = 100_000
MAX_LAUNCH_ARGS = 64
LAUNCH_PLACEHOLDERS = frozenset({"prompt", "workspace"})
TRUSTED_HOST_WARNING = (
    "trusted_host: {name} runs unsandboxed with your user's full access to this Mac "
    "and the network. It works in a copy of the project, never your checkout."
)


class DomainError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ProjectionReader(Protocol):
    def projection(self, kind: str, identifier: str) -> dict[str, object] | None: ...

    def projections(self, kind: str) -> list[dict[str, object]]: ...


@dataclass(slots=True)
class Context:
    now: str
    new_id: Callable[[], str]


@dataclass(slots=True)
class Decision:
    result: dict[str, object]
    events: list[NewEvent] = field(default_factory=list)
    projections: list[tuple[str, str, Mapping[str, object]]] = field(default_factory=list)
    effects: list[NewEffect] = field(default_factory=list)

    def event(self, ctx: Context, type_: str, kind: str, identifier: str, payload: Mapping[str, object]) -> None:
        self.events.append(NewEvent(ctx.new_id(), type_, kind, identifier, dict(payload)))

    def put(self, kind: str, document: Mapping[str, object]) -> None:
        self.projections.append((kind, str(document["id"]), dict(document)))

    def effect(self, ctx: Context, kind: str, payload: Mapping[str, object]) -> None:
        self.effects.append(NewEffect(ctx.new_id(), kind, dict(payload)))


Params = Mapping[str, object]


def _string(params: Params, key: str, *, max_length: int = 4096, required: bool = True) -> str | None:
    value = params.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise DomainError("invalid_params", f"{key} must be a non-empty string of at most {max_length} characters")
    return value


def _choice(params: Params, key: str, allowed: frozenset[str], default: str) -> str:
    value = params.get(key, default)
    if value not in allowed:
        raise DomainError("invalid_params", f"{key} must be one of: {', '.join(sorted(allowed))}")
    return str(value)


def _require(reader: ProjectionReader, kind: str, identifier: str) -> dict[str, object]:
    document = reader.projection(kind, identifier)
    if document is None:
        raise DomainError("not_found", f"{kind} {identifier} not found")
    return document


def _slug(goal: str, identifier: str) -> str:
    words = re.findall(r"[a-z0-9]+", goal.lower())[:6]
    base = "-".join(words)[:48].strip("-") or "plan"
    return f"{base}-{identifier[:8]}"


# --- commands -------------------------------------------------------------


def project_register(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    raw_path = _string(params, "path")
    path = Path(raw_path).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise DomainError("invalid_params", "path must be an existing absolute directory")
    path = path.resolve()
    project_id = str(uuid.uuid5(PROJECT_NAMESPACE, str(path)))
    existing = reader.projection("project", project_id)
    if existing is not None:
        return Decision({"project": existing})
    project = {"id": project_id, "path": str(path), "name": path.name, "registered_at": ctx.now}
    decision = Decision({"project": project})
    decision.event(ctx, "project.registered", "project", project_id, {"project": project})
    decision.put("project", project)
    return decision


def plan_create(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    project = _require(reader, "project", _string(params, "project_id"))
    goal = _string(params, "goal", max_length=MAX_GOAL_CHARS)
    implicit = params.get("implicit", False)
    if not isinstance(implicit, bool):
        raise DomainError("invalid_params", "implicit must be a boolean")
    plan_id, step_id = ctx.new_id(), ctx.new_id()
    step = {
        "id": step_id,
        "plan_id": plan_id,
        "ordinal": 1,
        "title": goal.strip().splitlines()[0][:200],
        "instructions": goal,
        "acceptance_check": {"kind": "manual", "description": "Operator review of the step's diff."},
        "depends_on": [],
        "file_set": [],
        "sensitivity": _choice(params, "sensitivity", frozenset({"low", "medium", "high"}), "low"),
        "status": "pending",
    }
    plan = {
        "id": plan_id,
        "project_id": project["id"],
        "goal": goal,
        "slug": _slug(goal, plan_id),
        "implicit": implicit,
        "status": "draft",
        "branch": None,
        "base_commit": None,
        "worktree_path": None,
        "step_ids": [step_id],
        "created_at": ctx.now,
        "updated_at": ctx.now,
    }
    decision = Decision({"plan": plan, "steps": [step]})
    decision.event(ctx, "plan.created", "plan", plan_id, {"plan": plan})
    decision.event(ctx, "step.created", "step", step_id, {"step": step})
    decision.put("plan", plan)
    decision.put("step", step)
    return decision


def plan_approve(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    plan = _require(reader, "plan", _string(params, "plan_id"))
    if plan["status"] != "draft":
        raise DomainError("invalid_state", f"plan is {plan['status']}, not draft")
    plan = {**plan, "status": "approved", "updated_at": ctx.now}
    decision = Decision({"plan": plan})
    decision.event(ctx, "plan.approved", "plan", str(plan["id"]), {"plan_id": plan["id"]})
    decision.put("plan", plan)
    return decision


def _launch_args(params: Params, driver: str) -> list[str] | None:
    value = params.get("launch_args")
    if driver != "custom":
        if value is not None:
            raise DomainError("invalid_params", "launch_args is only accepted for the custom driver")
        return None
    if (
        not isinstance(value, list)
        or not 0 < len(value) <= MAX_LAUNCH_ARGS
        or not all(isinstance(argument, str) and argument and len(argument) <= 4096 for argument in value)
    ):
        raise DomainError("invalid_params", f"launch_args must be 1-{MAX_LAUNCH_ARGS} non-empty strings")
    for argument in value:
        names = re.findall(r"{([^{}]*)}", argument)
        stray = re.sub(r"{[^{}]*}", "", argument)
        if not set(names) <= LAUNCH_PLACEHOLDERS or "{" in stray or "}" in stray:
            raise DomainError("invalid_params", "launch_args may only use the {prompt} and {workspace} placeholders")
    if not any("{prompt}" in argument for argument in value):
        raise DomainError("invalid_params", "launch_args must contain the {prompt} placeholder")
    return list(value)


def profile_connect(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    """Connect a local agent CLI. It keeps its own sign-in; nothing secret is stored."""
    driver = _choice(params, "driver", DRIVERS, "")
    executable = Path(_string(params, "executable")).expanduser()
    if not executable.is_absolute():
        raise DomainError("invalid_params", "executable must be an absolute path")
    try:
        resolved = executable.resolve(strict=True)
    except OSError as error:
        raise DomainError("invalid_params", "executable does not exist") from error
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise DomainError("invalid_params", "executable must be a runnable file")
    # Keep the path the operator chose (e.g. /opt/homebrew/bin/claude), not its
    # versioned target, so the profile survives package upgrades. The runner
    # resolves it again at every launch.
    stable = Path(os.path.abspath(executable))
    profile_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"odessus/profile/{stable}"))
    profile = {
        "id": profile_id,
        "display_name": _string(params, "display_name", max_length=200, required=False) or stable.name,
        "driver": driver,
        "executable": str(stable),
        "launch_args": _launch_args(params, driver),
        "readiness": "connected",
        "connected_at": ctx.now,
    }
    existing = reader.projection("agent_profile", profile_id)
    if existing is not None and {**existing, "connected_at": ctx.now} == profile:
        return Decision({"profile": existing})
    decision = Decision({"profile": profile})
    decision.event(ctx, "profile.connected", "agent_profile", profile_id, {"profile": profile})
    decision.put("agent_profile", profile)
    return decision


def thread_send(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    text = _string(params, "text", max_length=MAX_MESSAGE_CHARS)
    thread_id = _string(params, "thread_id", required=False)
    decision = Decision({})
    if thread_id is None:
        step = _require(reader, "step", _string(params, "step_id"))
        plan = _require(reader, "plan", str(step["plan_id"]))
        if plan["status"] not in {"approved", "running"}:
            raise DomainError("invalid_state", "the plan must be approved before work starts")
        target = _choice(params, "execution_target", EXECUTION_TARGETS, "seatbelt")
        profile_id = _string(params, "agent_profile_id")
        driver = _choice(params, "driver", DRIVERS, "custom")
        if target == "trusted_host":
            # The connected profile, not the caller, says which CLI this is.
            driver = str(_require(reader, "agent_profile", profile_id)["driver"])
        thread_id = ctx.new_id()
        thread = {
            "id": thread_id,
            "plan_id": plan["id"],
            "step_id": step["id"],
            "agent_profile_id": profile_id,
            "provider_ref": {"driver": driver, "native_session_id": None},
            "permission_mode": _choice(params, "permission_mode", PERMISSION_MODES, "supervised"),
            "execution_target": target,
            "status": "idle",
        }
        decision.event(ctx, "thread.created", "thread", thread_id, {"thread": thread})
    else:
        thread = _require(reader, "thread", thread_id)
        plan = _require(reader, "plan", str(thread["plan_id"]))
        step = _require(reader, "step", str(thread["step_id"]))
    runs = [run for run in reader.projections("run") if run["thread_id"] == thread_id]
    if any(run["status"] in ACTIVE_RUN_STATES for run in runs):
        raise DomainError("run_active", "the thread already has an active run")

    trusted_host = thread["execution_target"] == "trusted_host"
    if trusted_host:
        if step["sensitivity"] == "high":
            raise DomainError("blocked", "high-sensitivity steps never run on trusted_host")
        profile = _require(reader, "agent_profile", str(thread["agent_profile_id"]))

    run = {
        "id": ctx.new_id(),
        "thread_id": thread_id,
        "ordinal": len(runs) + 1,
        "status": "waiting" if trusted_host else "queued",
        "isolation_mode": "none",
        "checkpoint_id": None,
        "requested_at": ctx.now,
        "started_at": None,
        "completed_at": None,
    }
    thread = {**thread, "status": "waiting" if trusted_host else "running"}
    launch = {
        "run_id": run["id"],
        "thread_id": thread_id,
        "agent_profile_id": thread["agent_profile_id"],
        "execution_target": thread["execution_target"],
        "permission_mode": thread["permission_mode"],
        "text": text,
    }
    decision.event(ctx, "run.queued", "run", str(run["id"]), {"run": run, "text": text})
    if trusted_host:
        # Every trusted_host launch waits for its own operator approval.
        approval = {
            "id": ctx.new_id(),
            "kind": "trusted_host_launch",
            "run_id": run["id"],
            "thread_id": thread_id,
            "status": "pending",
            "warning": TRUSTED_HOST_WARNING.format(name=profile["display_name"]),
            "launch": launch,
            "requested_at": ctx.now,
            "decided_at": None,
        }
        decision.event(ctx, "approval.requested", "approval", str(approval["id"]), {"approval": approval})
        decision.put("approval", approval)
        decision.result["approval"] = approval
    else:
        decision.effect(ctx, "provider.turn.start", launch)
    if plan["status"] == "approved":
        plan = {**plan, "status": "running", "updated_at": ctx.now}
        decision.put("plan", plan)
    decision.put("thread", thread)
    decision.put("run", run)
    decision.result.update({"thread": thread, "run": run})
    return decision


def _pending_approval(reader: ProjectionReader, run_id: object) -> dict[str, object] | None:
    for approval in reader.projections("approval"):
        if approval["run_id"] == run_id and approval["status"] == "pending":
            return approval
    return None


def _end_waiting_run(
    decision: Decision, reader: ProjectionReader, ctx: Context, run: dict[str, object], status: str, reason: str
) -> dict[str, object]:
    run = {**run, "status": status, "completed_at": ctx.now}
    thread = {**_require(reader, "thread", str(run["thread_id"])), "status": "idle"}
    decision.event(
        ctx, f"run.{status}", "run", str(run["id"]), {"run_id": run["id"], "exit_code": None, "reason": reason}
    )
    decision.put("run", run)
    decision.put("thread", thread)
    return run


def approval_decide(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    approval = _require(reader, "approval", _string(params, "approval_id"))
    choice = _choice(params, "decision", frozenset({"grant", "deny"}), "")
    if approval["status"] != "pending":
        raise DomainError("invalid_state", f"approval is {approval['status']}")
    run = _require(reader, "run", str(approval["run_id"]))
    if run["status"] != "waiting":
        raise DomainError("invalid_state", f"run is {run['status']}, not waiting")
    approval = {**approval, "status": "granted" if choice == "grant" else "denied", "decided_at": ctx.now}
    decision = Decision({})
    decision.event(ctx, f"approval.{approval['status']}", "approval", str(approval["id"]), {"approval_id": approval["id"]})
    decision.put("approval", approval)
    if choice == "grant":
        run = {**run, "status": "queued"}
        thread = {**_require(reader, "thread", str(run["thread_id"])), "status": "running"}
        decision.effect(ctx, "provider.turn.start", {**approval["launch"], "approval_id": approval["id"]})
        decision.put("run", run)
        decision.put("thread", thread)
    else:
        run = _end_waiting_run(decision, reader, ctx, run, "cancelled", "operator denied the trusted_host launch")
    decision.result = {"approval": approval, "run": run}
    return decision


def run_interrupt(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    run = _require(reader, "run", _string(params, "run_id"))
    if run["status"] not in ACTIVE_RUN_STATES:
        raise DomainError("invalid_state", f"run is {run['status']}")
    decision = Decision({"run": run})
    approval = _pending_approval(reader, run["id"]) if run["status"] == "waiting" else None
    if approval is not None:
        # Nothing was launched; withdraw the approval and end the run here.
        approval = {**approval, "status": "withdrawn", "decided_at": ctx.now}
        decision.event(ctx, "approval.withdrawn", "approval", str(approval["id"]), {"approval_id": approval["id"]})
        decision.put("approval", approval)
        decision.result["run"] = _end_waiting_run(decision, reader, ctx, run, "interrupted", "interrupted before approval")
        return decision
    decision.event(ctx, "run.interrupt_requested", "run", str(run["id"]), {"run_id": run["id"]})
    decision.effect(ctx, "provider.turn.interrupt", {"run_id": run["id"]})
    return decision


# --- internal commands (effect results; never exposed over RPC) ------------


def run_started(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    run = _require(reader, "run", _string(params, "run_id"))
    if run["status"] not in {"queued", "starting"}:
        return Decision({"run": run})  # late or duplicate result: ignore
    run = {
        **run,
        "status": "running",
        "isolation_mode": _choice(params, "isolation_mode", EXECUTION_TARGETS | {"none"}, "none"),
        "started_at": ctx.now,
    }
    decision = Decision({"run": run})
    decision.event(
        ctx,
        "run.started",
        "run",
        str(run["id"]),
        {"run_id": run["id"], "isolation_mode": run["isolation_mode"], "process": params.get("process")},
    )
    decision.put("run", run)
    return decision


def run_finished(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    run = _require(reader, "run", _string(params, "run_id"))
    if run["status"] in TERMINAL_RUN_STATES:
        return Decision({"run": run})
    status = _choice(params, "status", TERMINAL_RUN_STATES, "failed")
    run = {**run, "status": status, "completed_at": ctx.now}
    thread = _require(reader, "thread", str(run["thread_id"]))
    thread = {**thread, "status": "failed" if status == "failed" else "idle"}
    decision = Decision({"run": run})
    decision.event(
        ctx,
        f"run.{status}",
        "run",
        str(run["id"]),
        {
            "run_id": run["id"],
            "exit_code": params.get("exit_code"),
            "reason": params.get("reason"),
        },
    )
    decision.put("run", run)
    decision.put("thread", thread)
    return decision


def run_output(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    run = _require(reader, "run", _string(params, "run_id"))
    if run["status"] != "running":
        return Decision({"run_id": run["id"]})  # late output: the log file has it
    offset, length = params.get("offset"), params.get("length")
    if not all(isinstance(value, int) and value >= 0 for value in (offset, length)):
        raise DomainError("invalid_params", "offset and length must be non-negative integers")
    text = params.get("text")
    if not isinstance(text, str):
        raise DomainError("invalid_params", "text must be a string")
    decision = Decision({"run_id": run["id"]})
    decision.event(
        ctx,
        "run.output",
        "run",
        str(run["id"]),
        {
            "run_id": run["id"],
            "stream": _choice(params, "stream", frozenset({"stdout", "stderr"}), ""),
            "offset": offset,
            "length": length,
            "text": text,
            "truncated": params.get("truncated") is True,
        },
    )
    return decision


Handler = Callable[[ProjectionReader, Params, Context], Decision]

PUBLIC_COMMANDS: Mapping[str, Handler] = {
    "project.register": project_register,
    "plan.create": plan_create,
    "plan.approve": plan_approve,
    "thread.send": thread_send,
    "run.interrupt": run_interrupt,
    "profile.connect": profile_connect,
    "approval.decide": approval_decide,
}

INTERNAL_COMMANDS: Mapping[str, Handler] = {
    "run.started": run_started,
    "run.finished": run_finished,
    "run.output": run_output,
}
