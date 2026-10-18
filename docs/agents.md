# Odessus Agent Integration Contract

> **Pending rewrite (Phase 0, 2026-10-19).** This contract predates the final
> plan in `superpowers/specs/2026-10-19-odessus-unified-plan.md`. It will be
> regenerated from `contracts/` once the daemon RPC exists. Current behavior:
> the Wasmtime tier is removed, and Docker / Apple VM are deferred and only
> routable with `--enable-deferred-backends`.

Odessus is the execution plane for coding agents. Agent CLIs (Codex, Claude
Code, OpenCode, or any process that can run a binary and read JSON) drive it
through two stable commands. Odessus performs **no model inference, holds no
provider credentials, and never executes agent intent directly** — every
request passes through the deterministic policy engine and returns replayable
evidence.

## Commands

```bash
odessus schema task                      # machine-readable request schema
odessus run --repository <path> --task <task.json> --enable-deferred-backends --json
odessus run --repository <path> --task <task.json> --enable-deferred-backends --exec -- <command...>
```

Generate a task request with `odessus schema task`; validate it locally; submit
it with `run`. Unknown fields, bad enum values, and non-numeric limits are
rejected before any workspace is touched.

With `--exec`, everything after `--` runs *inside* the isolated backend. The
task must declare `shell` or `native_processes` for this to be accepted;
otherwise the request is rejected as `invalid_task`. Captured output is stored
as `stdout.txt` / `stderr.txt` in the session's evidence directory.

## Response contract (`--json`)

Exactly **one JSON object on stdout**; diagnostics go to stderr.

```json
{
  "session_id": "…",
  "decision": {
    "selected_tier": "tier2",
    "selected_backend": "docker",
    "reasons": ["…"],
    "denied_capabilities": [],
    "approval_required": false
  },
  "result": { "status": "succeeded", "value": "sha256:…", "error": null },
  "original_unchanged": true,
  "cleanup_status": "clean",
  "evidence": {
    "session_directory": "…",
    "decision": "…/decision.json",
    "events": "…/events.jsonl",
    "result": "…/result.json"
  }
}
```

Field names are stable; evidence files answer who decided what, which hashes
were used, whether the runtime started, and whether cleanup succeeded.

## Exit codes

| Code | Meaning |
| ---- | ------- |
| `0` | execution succeeded |
| `2` | blocked or unavailable (policy denial, backend unavailable, host cannot run Firecracker) |
| `3` | execution failed or invalid request (`error.code = "invalid_task"`) |

A malformed task yields `{"error": {"code": "invalid_task", "details": [ … ]}}`
on stdout with exit code `3` — never a traceback.

## Secrets

Agent CLIs need provider credentials. Odessus never stores them in images or
evidence:

```bash
# one-time setup — file must be chmod 600
mkdir -p ~/.odessus && printf 'ANTHROPIC_API_KEY=sk-ant-…\n' > ~/.odessus/secrets.env
chmod 600 ~/.odessus/secrets.env

odessus run … --enable-deferred-backends --secret ANTHROPIC_API_KEY --exec -- claude -p "fix the test"
```

`--secret KEY` (repeatable) pulls named keys from `~/.odessus/secrets.env`
(override: `ODESSUS_SECRETS_FILE`) and injects them as environment variables
into that session's container only. Every evidence write is scrubbed: if a
secret value ever shows up in output, it is stored as `[REDACTED]`.

## Hard boundaries

- Agents receive **no shell and no direct backend access**. Capabilities such
  as `shell`, `agent_cli`, or `full_workspace` route to an isolated Tier 2 backend;
  if that backend is unavailable the result is `blocked` — the system never
  silently downgrades to a weaker sandbox.
- High-sensitivity requests stay blocked until an operator re-runs with
  explicit approval (`--approve-high`).
- Every session runs in a disposable copy of the repository; the original
  checkout is hash-verified before and after (`original_unchanged`).
- Concurrent sessions are bounded (`ODESSUS_MAX_SESSIONS`, default `4`);
  saturated capacity returns a structured blocked result instead of queueing.
