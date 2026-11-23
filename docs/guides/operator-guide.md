# Odessus Phase 1 operator guide

This guide covers the local TUI path plus the opt-in Apple
Virtualization.framework executor. The TUI owns operator status and
trusted-host managed sessions; isolated Apple VM execution is launched through
the local CLI. It does not add a provider login, credential store, or network
service.

## Prerequisites

Use the repository's supported runtimes:

```bash
uv sync
cd apps/tui
bun install --frozen-lockfile
cd ../..
```

The TUI expects the owner-controlled PostgreSQL 17 + pgvector store on the
Unix socket at `~/.odessus/postgres-socket`.

```bash
brew services start postgresql@17
uv run python - <<'PY'
from pathlib import Path
from odessus.control_store import ControlStore

store = ControlStore(
    socket_directory=Path.home() / ".odessus" / "postgres-socket",
    database="odessus",
)
print(store.initialize())
print(store.health())
PY
```

Odessus does not fall back to SQLite and does not open a PostgreSQL TCP
listener. If the store is unavailable, the TUI remains fail-closed.

## Start the TUI

From the repository you want to operate on:

```bash
uv run odessus tui
```

`odessus tui` passes the current directory as `ODESSUS_REPOSITORY` unless that
variable is already set. To choose another existing repository explicitly:

```bash
ODESSUS_REPOSITORY=/absolute/path/to/repository uv run odessus tui
```

The TUI starts one local Python `tui-adapter` process and exchanges bounded
version-1 JSON-lines messages over stdio. It opens no HTTP or TCP listener.
Apple VM readiness is displayed as a probe; the TUI does not boot a VM at
startup.

## Fast CLI-only MVP demo

Use this when you want to prove the real agent process path before opening the
TUI. It uses the installed CLI, not a fixture agent:

```bash
uv run odessus agent discover --json
uv run odessus agent run \
  --agent codex \
  --repository "$PWD" \
  --prompt "Report the repository name and list its top-level files." \
  --confirm-trusted-host
```

Known headless profiles are `pi`, `opencode`, `codex`, `claude`, `agy`
(Antigravity), and `gemini`. An unlisted local CLI can be run with an explicit
argv template, for example:

```bash
uv run odessus agent run \
  --executable "$(command -v clot)" \
  --launch-arg=--print \
  --launch-arg={prompt} \
  --repository "$PWD" \
  --prompt "Report the current workspace." \
  --confirm-trusted-host
```

The runner probes `--version`, launches the selected CLI in a disposable copy,
streams bounded stdout/stderr while it runs, and exits with evidence paths.
`--json` keeps stdout to one final JSON document and streams child output to
stderr. Trusted-host is deliberately shown as **not isolated** and inherits the
operator's normal host/network permissions.

## Run an opt-in local Apple VM operation

Build the signed macOS helper and Linux arm64 guest agent, and provide a local
ARM64 kernel plus a rootfs containing `/usr/local/bin/odessus-guest`:

```bash
scripts/build-apple-virtualization-helper.sh
scripts/build-apple-guest-agent.sh
export ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR=/absolute/path/to/odessus-apple-vm
export ODESSUS_APPLE_VIRTUALIZATION_KERNEL=/absolute/path/to/Image
export ODESSUS_APPLE_VIRTUALIZATION_ROOTFS=/absolute/path/to/rootfs.ext4
uv run odessus virtualization doctor --json
```

The real lifecycle proof is explicit and local-only:

```bash
ODESSUS_APPLE_VIRTUALIZATION_INTEGRATION=1 \
  scripts/verify-apple-virtualization-helper.sh
```

The helper uses AF_VSOCK and virtio-fs without a guest network device. Missing
assets, an unsigned helper, or a missing guest agent are unavailable states;
there is no Docker, trusted-host, SSH, or cloud VM fallback when Apple VM
isolation is selected. See [the asset contract](apple-vm-assets.md).

## Connect a local agent CLI

1. Press `/`, type `profiles`, and press Enter to open **Profiles**.
2. Use `↑`/`↓` to select a discovered `pi`, `opencode`, `codex`, `claude`, `agy`, or `gemini` executable.
3. Press `p` to run the bounded executable-version probe.
4. Press `c` to explicitly connect the probed profile.
5. Press `/`, type `session`, and press Enter to return to the launch view.

Discovery only checks those known executable names on `PATH`. To register an
unlisted local CLI, press `r` and enter its absolute executable path followed by
an argv template containing `{prompt}` (for example `--print {prompt}`). The
profile is stored without credentials and must still be probed and connected.
A connected profile means the local executable was
operator-confirmed; provider authentication, membership, and billing remain
**unverified** and are never stored by Odessus. By default, LM Studio routes
turns across connected profiles. Use `/profile-select` to explicitly run the
next turns with a connected profile; use `/auto-route` to return control to LM
Studio. `/router-model` cycles the local LM Studio router model for subsequent
routed turns. Odessus reports that router model per turn; downstream CLI model
selection remains owned by each CLI and is shown as not reported.

## Review approvals and extensions

- Press `/`, type `approvals`, and press Enter to inspect pending capability
  requests. Each request shows the requesting session/agent, exact scope,
  justification, and expiry. Press `a` to grant a one-use, five-minute
  session-scoped approval or `d` to deny it.
- Press `/`, type `extensions`, and press Enter to inspect registered local
  `skill`/`mcp` manifests. Press `r` and enter an absolute manifest path to
  register metadata and its SHA-256 digest.
  Registration does not mutate a provider's global configuration; application
  remains adapter-gated.

Unavailable approval or extension data is shown as unavailable rather than
replaced with placeholder rows.

## Launch a trusted-host session

1. Open the launch **Session** view with `/session` and confirm the displayed
   repository path.
2. Type a non-blank prompt and press Enter.
3. On the first turn, the chat asks for trusted-host confirmation. Press `/`,
   type `trust`, and press Enter; the pending turn then launches.
4. Later turns can be submitted directly while the acknowledgement remains
   active.

Launch is rejected when the profile is not connected, the repository is not an
existing directory, or the prompt is blank. A turn never launches without the
explicit `/trust` acknowledgement.
Every accepted launch is recorded as:

- `execution_mode: trusted_host`
- `isolation_mode: trusted_host`
- `network: host_default`

Trusted-host is broad host trust, not a sandbox. Odessus supervises the child
process and uses a copied workspace, but the child can use the macOS user's
host and network access. Odessus does not inject its secret store into this
process or claim network isolation.

## Observe and cancel sessions

1. Press `/`, type `sessions`, and press Enter to open **Sessions**.
2. Use `↑`/`↓` to select a managed session.
3. Review its state, profile, repository, isolation warning, PID, and evidence
   directory.
4. The output tail is read through a bounded cursor-based stdio call and
   refreshes while the process is managed. Truncation is shown explicitly.
5. Press `/`, type `cancel`, and press Enter to request cancellation of the
   selected active session.

Sessions run in disposable copied workspaces. The original checkout is hashed
before launch and checked after process completion; the copied workspace is
cleaned up by the supervisor.

## Evidence

The Sessions view displays the evidence directory. A completed or cancelled
session may contain:

- `decision.json` — selected policy decision;
- `events.jsonl` — lifecycle events;
- `stdout.txt` and `stderr.txt` — bounded local output; and
- `result.json` — process status, truncation state, and checkout result.

The default evidence records the prompt digest, not the prompt text. Output is
local and should still be treated as potentially sensitive project material.

## Keyboard reference

| Key | Current action |
| --- | --- |
| `/` | Command palette and view navigation |
| `↑`/`↓` | Select a profile, approval, extension, or session |
| `Enter` | Submit the chat prompt or selected command |
| `a`/`d` | Approve or deny the selected approval |
| `p`/`c` | Probe or connect the selected profile |
| `Ctrl+C` | Exit the TUI |

Navigation no longer uses function keys. Trusted-host confirmation is an
explicit `/trust` command in the session chat.

## Fail-closed troubleshooting

A visible `UNAVAILABLE` state means the local control-plane boundary did not
return a trusted response. Check the PostgreSQL socket and schema first:

```bash
uv run python - <<'PY'
from pathlib import Path
from odessus.control_store import ControlStore

store = ControlStore(
    socket_directory=Path.home() / ".odessus" / "postgres-socket",
    database="odessus",
)
print(store.health())
PY
```

Do not work around an unavailable state by enabling a database TCP listener,
entering a provider credential into Odessus, or launching the agent directly
outside the supervisor.

The Docker and Apple Virtualization paths are not prerequisites for the
currently wired trusted-host TUI path. Docker remains separately reported
until its local daemon and image prerequisites exist. Apple Virtualization is
reported unavailable until its signed helper and local kernel/rootfs/guest
assets exist.

## Verification

```bash
PYTHONPATH=server uv run --no-project --with pytest python -m pytest tests -q
cd apps/tui
bun run typecheck
bun test
```

The automated suite uses deterministic fakes and harmless fixtures. It does
not use a real provider account.

See the [Phase 1 specification](../superpowers/specs/2026-08-27-trusted-host-control-plane-mvp.md)
and the [pickup record](../superpowers/PICKUP.md) for the implementation contract
and remaining work.
