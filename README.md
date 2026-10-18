# Odessus

Odessus is a local execution and supervision plane for coding-agent work. It
keeps deterministic policy, evidence, disposable workspaces, and runtime
selection separate from the agent CLI that proposes work.

## Repository layout

```text
server/odessus/       Production Python package
  control_store.py    PostgreSQL + pgvector readiness boundary
  *_executor.py       Docker, Apple VM, and Firecracker adapters (deferred)
contracts/            JSON Schema contracts for the daemon RPC, events, and domain
apple-virtualization-helper/  Signed macOS Virtualization.framework helper
guest-agent/            Linux arm64 AF_VSOCK guest agent
tests/unit/           Fast deterministic tests; no real runtime required
tests/integration/    Environment-gated real-runtime proofs
tests/fixtures/       Repositories, task JSON, and harmless test data
docs/                 Specs, Phase 1 plan, roadmap, and integration contract
```

## Current implementation status

| Area | Status | How to check |
| --- | --- | --- |
| Direction | Final plan signed off; Phase 0 hygiene in progress | `docs/superpowers/specs/2026-10-19-odessus-unified-plan.md` |
| Wasmtime tier | Removed in Phase 0 | Read-only analysis now needs an isolated backend and is blocked when none is enabled. |
| Container runtime | OrbStack preferred; probe locally | `uv run odessus docker doctor --json` |
| Docker real isolated execution | **Deferred**: executor kept, routed only with `--enable-deferred-backends`; proof opt-in | Requires a locally materialized digest-pinned image and static egress proxy binary. |
| Apple Virtualization.framework | **Deferred**: executor kept, routed only with `--enable-deferred-backends`; real proof opt-in | Signed helper and Linux arm64 guest assets are environment-owned; run the doctor before execution. |
| Shared local backend probe | Ready | `odessus virtualization doctor --json` and the TUI overview report host readiness; Hyper-V/WSL2 execution is deferred. |
| PostgreSQL + pgvector control store | Ready | Run the local-store check below. |
| OpenTUI operator TUI | Phase 1 local operator surface | Bun/OpenTUI React shell wires profile discovery/probe/connect, explicit custom profiles, session launch/cancel, bounded output, approval decisions, and local skill/MCP manifest registration through versioned stdio; provider authentication and extension application remain unverified/adapter-gated. |
| Firecracker | Deferred, code retained | Requires a future genuine Linux/KVM host. |

## Start local development

```bash
cd /Users/subham/Dev/Odessus
uv sync
```

Start the already configured local PostgreSQL 17 service when it is not
running:

```bash
brew services start postgresql@17
```

Start OrbStack from macOS before Docker work. Odessus addresses the `orbstack`
context explicitly when it is running and never changes your global Docker
context; another reachable Docker-compatible daemon is fallback. The doctor
must be ready before a Docker task is attempted:

```bash
uv run odessus docker doctor --json
```

Expected result while OrbStack is running:

```json
{"available": true, "runtime": "orbstack", "issues": []}
```

## Check whether local prerequisites are steady

```bash
PG17=/opt/homebrew/opt/postgresql@17/bin
SOCKET="$HOME/.odessus/postgres-socket"

# PostgreSQL is accepting Unix-socket connections.
"$PG17/pg_isready" -h "$SOCKET" -d odessus

# pgvector is installed; an empty first line confirms TCP listening is disabled.
"$PG17/psql" -h "$SOCKET" -d odessus -Atqc \
  "show listen_addresses; select extversion from pg_extension where extname = 'vector'"

# Docker daemon is ready.
uv run odessus docker doctor --json
```

A healthy PostgreSQL result ends with `0.8.6` (or a later installed pgvector
version). PostgreSQL is intentionally Unix-socket-only; do not enable a TCP
listener for Odessus.

## Local OrbStack Docker with allowlisted egress

Odessus never pulls images or changes the global Docker context. Materialize an
approved image yourself, resolve its local immutable digest, and build the
checked-in Linux arm64 egress proxy:

```bash
docker --context orbstack pull ubuntu:24.04
uv run odessus docker pin --image ubuntu:24.04 --json
scripts/build-docker-egress-proxy.sh
```

Configure only the destinations needed by the task. The default allowlist is
empty; entries are exact `host:port` values:

```bash
export ODESSUS_DOCKER_IMAGE='ubuntu@sha256:<digest-from-docker-pin>'
export ODESSUS_DOCKER_ALLOW_HOSTS='api.example.com:443'
export ODESSUS_DOCKER_EGRESS_PROXY_BINARY="$PWD/dist/odessus-egress-proxy"
```

For an allowlisted task that declares `shell` or `native_processes`, run with
`--enable-deferred-backends --exec`. The task container uses an internal Docker network and can leave it
only through the per-session proxy; missing enforcement blocks the session.

The real proof is opt-in and requires an image containing `sh` and `curl` plus
`example.com:443` in the explicit allowlist:

```bash
ODESSUS_DOCKER_INTEGRATION=1 \
  uv run --with pytest python -m pytest \
  tests/integration/test_docker_integration.py -q
```

`docker pin` and Odessus execution never invoke `docker pull`.

## Fast real-agent CLI MVP

The shortest honest demo path is the trusted-host CLI runner. It launches the
operator's already-installed agent executable (not a fake model), in a copied
workspace, under the existing process supervisor, with bounded live output and
evidence. Trusted-host is **not isolation**: the child inherits the user's
normal host/network permissions and provider login.

Discover the local profiles and their non-interactive launch templates:

```bash
uv run odessus agent discover --json
```

Run one real locally authenticated CLI; the acknowledgement is intentionally
required:

```bash
uv run odessus agent run \
  --agent codex \
  --repository "$PWD" \
  --prompt "Summarize the current MVP blockers in this repository." \
  --confirm-trusted-host
```

The same command supports `pi`, `opencode`, `claude`, `agy` (Antigravity), and
`gemini`. For an unlisted CLI such as a local `clot` executable, provide an
explicit tokenized headless template:

```bash
uv run odessus agent run \
  --executable "$(command -v clot)" \
  --launch-arg=--print \
  --launch-arg={prompt} \
  --repository "$PWD" \
  --prompt "Say which workspace you are operating in." \
  --confirm-trusted-host
```

Use `--json` for automation; child output is streamed on stderr and stdout
contains one final JSON result. The result points to `decision.json`,
`events.jsonl`, bounded stdout/stderr, and `result.json`.

For the TUI path, run `uv run odessus tui`, open `/profiles`, probe/connect
with `p` then `c`, return with F1, acknowledge trusted-host with F6, and submit
the prompt.

## Run Odessus now

Policy decisions can be previewed against the committed harmless fixture
repository without running anything:

```bash
uv run odessus decide \
  --repository tests/fixtures/demo_repo \
  --task tests/fixtures/tasks/read_only.json \
  --json
```

`odessus run` routes to Docker or the Apple VM only with
`--enable-deferred-backends` (or `ODESSUS_ENABLE_DEFERRED_BACKENDS=1`).
Without it, isolated tasks are blocked with a reason, never downgraded.

The control-store health seam can be checked directly; the TUI presents an
unavailable state when this boundary is not ready:

```bash
uv run python - <<'PY'
from pathlib import Path
from odessus.control_store import ControlStore

print(ControlStore(
    socket_directory=Path.home() / ".odessus" / "postgres-socket",
    database="odessus",
).health())
PY
```

## Local Apple VM (opt-in)

Build the signed helper and dependency-free Linux arm64 guest agent locally,
then provide an ARM64 kernel and rootfs containing the guest agent:

```bash
scripts/build-apple-virtualization-helper.sh
scripts/build-apple-guest-agent.sh
export ODESSUS_APPLE_VIRTUALIZATION_EXECUTOR=/absolute/path/to/odessus-apple-vm
export ODESSUS_APPLE_VIRTUALIZATION_KERNEL=/absolute/path/to/Image
export ODESSUS_APPLE_VIRTUALIZATION_ROOTFS=/absolute/path/to/rootfs.ext4
uv run odessus virtualization doctor --json
```

The integration proof is opt-in and runs only against those local assets:

```bash
ODESSUS_APPLE_VIRTUALIZATION_INTEGRATION=1 \
  scripts/verify-apple-virtualization-helper.sh
```

No cloud VM, SSH transport, or guest network device is used. See
[docs/apple-virtualization-assets.md](docs/apple-virtualization-assets.md).

## Tests

```bash
# Fast Python tests only.
uv run --with pytest python -m pytest tests/unit -q

# Full Python suite. Firecracker proof tests remain and skip until real Linux/KVM assets exist.
uv run --with pytest python -m pytest tests -q

# OpenTUI package (Bun 1.3+).
cd tui
bun install --frozen-lockfile
bun run typecheck
bun test
```

The current `bun run start` command opens the TUI shell and reads its initial
state from the local versioned stdio adapter; it does not bind a TCP/HTTP
listener. `odessus tui` launches the same Bun entry point. Use `F1`–`F5` to
switch views, `F6` to acknowledge trusted-host execution, Enter to submit the
session prompt, `↑/↓` in Sessions to select a managed session, and `F7` to
request cancellation of the selected active session.

See [docs/phase-1-operator-guide.md](docs/phase-1-operator-guide.md) for
profile, launch, observation, cancellation, evidence, and troubleshooting
steps. See [tests/README.md](tests/README.md) for test-tier rules. The Phase 1
implementation contract is in
[docs/superpowers/phases/2026-08-27-phase-1-trusted-host-tui-mvp.md](docs/superpowers/phases/2026-08-27-phase-1-trusted-host-tui-mvp.md).
