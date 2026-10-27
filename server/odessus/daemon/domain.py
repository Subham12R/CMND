"""Pure command decisions: (current projections, command) -> events, projections, effects.

Decisions perform no I/O. The command bus commits their output atomically,
and the effect worker performs side effects afterwards, feeding results back
through internal commands. Projection documents follow ``contracts/domain``.
"""

from __future__ import annotations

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


def thread_send(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    text = _string(params, "text", max_length=MAX_MESSAGE_CHARS)
    thread_id = _string(params, "thread_id", required=False)
    decision = Decision({})
    if thread_id is None:
        step = _require(reader, "step", _string(params, "step_id"))
        plan = _require(reader, "plan", str(step["plan_id"]))
        if plan["status"] not in {"approved", "running"}:
            raise DomainError("invalid_state", "the plan must be approved before work starts")
        thread_id = ctx.new_id()
        thread = {
            "id": thread_id,
            "plan_id": plan["id"],
            "step_id": step["id"],
            "agent_profile_id": _string(params, "agent_profile_id"),
            "provider_ref": {"driver": _choice(params, "driver", DRIVERS, "custom"), "native_session_id": None},
            "permission_mode": _choice(params, "permission_mode", PERMISSION_MODES, "supervised"),
            "execution_target": _choice(params, "execution_target", EXECUTION_TARGETS, "seatbelt"),
            "status": "idle",
        }
        decision.event(ctx, "thread.created", "thread", thread_id, {"thread": thread})
    else:
        thread = _require(reader, "thread", thread_id)
        plan = _require(reader, "plan", str(thread["plan_id"]))
    runs = [run for run in reader.projections("run") if run["thread_id"] == thread_id]
    if any(run["status"] in ACTIVE_RUN_STATES for run in runs):
        raise DomainError("run_active", "the thread already has an active run")

    run = {
        "id": ctx.new_id(),
        "thread_id": thread_id,
        "ordinal": len(runs) + 1,
        "status": "queued",
        "isolation_mode": "none",
        "checkpoint_id": None,
        "requested_at": ctx.now,
        "started_at": None,
        "completed_at": None,
    }
    thread = {**thread, "status": "running"}
    decision.event(ctx, "run.queued", "run", str(run["id"]), {"run": run, "text": text})
    decision.effect(
        ctx,
        "provider.turn.start",
        {
            "run_id": run["id"],
            "thread_id": thread_id,
            "agent_profile_id": thread["agent_profile_id"],
            "execution_target": thread["execution_target"],
            "permission_mode": thread["permission_mode"],
            "text": text,
        },
    )
    if plan["status"] == "approved":
        plan = {**plan, "status": "running", "updated_at": ctx.now}
        decision.put("plan", plan)
    decision.put("thread", thread)
    decision.put("run", run)
    decision.result = {"thread": thread, "run": run}
    return decision


def run_interrupt(reader: ProjectionReader, params: Params, ctx: Context) -> Decision:
    run = _require(reader, "run", _string(params, "run_id"))
    if run["status"] not in ACTIVE_RUN_STATES:
        raise DomainError("invalid_state", f"run is {run['status']}")
    decision = Decision({"run": run})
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


Handler = Callable[[ProjectionReader, Params, Context], Decision]

PUBLIC_COMMANDS: Mapping[str, Handler] = {
    "project.register": project_register,
    "plan.create": plan_create,
    "plan.approve": plan_approve,
    "thread.send": thread_send,
    "run.interrupt": run_interrupt,
}

INTERNAL_COMMANDS: Mapping[str, Handler] = {
    "run.started": run_started,
    "run.finished": run_finished,
}
