# Local Docker Allowlisted Egress Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run OrbStack-backed Docker sessions with exact, operator-supplied network destinations and no direct external route from the task container.

**Architecture:** A task container joins only a Docker `--internal` network. A per-session gateway container, using the same verified application image and a locally compiled static proxy binary, joins that internal network and the configured external `bridge` network. The gateway validates exact `host:port` destinations and the task receives proxy variables; absent or failed enforcement blocks the task.

**Tech Stack:** Python 3.11, existing `DockerExecutor`/`SessionRunner`, Docker CLI with explicit `--context orbstack`, Go standard library for the static HTTP/HTTPS CONNECT proxy, pytest/unittest, and opt-in integration tests.

**Spec:** `docs/superpowers/specs/2026-09-16-local-docker-allowlisted-egress-design.md`

**Execution status:** Implementation and local verification complete; the real
OrbStack proof remains pending because no approved image is materialized.

## Global Constraints

- OrbStack is addressed explicitly through `docker --context orbstack`; no `docker context use` or global context mutation.
- The default allowlist is empty; only exact normalized `host:port` values supplied by the operator are accepted.
- The task container uses a user-defined Docker `--internal` network and never uses host networking or direct bridge networking.
- The egress gateway is read-only, non-privileged, capability-dropped, and uses a locally supplied static Linux arm64 binary.
- No image, proxy binary, endpoint, DNS service, or provider credential is downloaded automatically.
- `network: none` remains the existing no-network mode; `network: allowlisted` fails closed when its gateway contract is incomplete.
- Existing Apple Virtualization, Firecracker, trusted-host, and provider-auth behavior is unchanged.
- Every task operation remains bounded, evidence records the actual network enforcement, and cleanup failures are visible.

---

### Task 1: Add typed allowlist parsing and executor configuration tests

**Files:**
- Create: `server/odessus/egress_policy.py`
- Modify: `server/odessus/docker_executor.py`
- Test: `tests/unit/test_egress_policy.py`
- Test: `tests/unit/test_docker_executor.py`

**Interfaces:**
- `EgressDestination.parse(value: str) -> EgressDestination` accepts one exact `host:port` and rejects schemes, paths, wildcards, missing ports, invalid ports, and whitespace.
- `EgressAllowlist.from_values(values: Iterable[str]) -> EgressAllowlist` normalizes, deduplicates, and sorts destinations; an empty value produces an empty allowlist.
- `EgressAllowlist.from_csv(value: str | None) -> EgressAllowlist` parses `ODESSUS_DOCKER_ALLOW_HOSTS` without treating malformed entries as absent.
- `DockerExecutor(..., allowlist: EgressAllowlist | None = None, egress_proxy_binary: Path | None = None, external_network: str = "bridge")` consumes the typed policy.

- [x] **Step 1: Write the failing allowlist tests.**

```python
class EgressAllowlistTests(unittest.TestCase):
    def test_normalizes_deduplicates_and_sorts_exact_destinations(self):
        policy = EgressAllowlist.from_values([
            "API.Example.com:443",
            "api.example.com:443",
        ])
        self.assertEqual(policy.values, ("api.example.com:443",))

    def test_rejects_wildcards_schemes_paths_and_invalid_ports(self):
        for value in ("*.example.com:443", "https://example.com:443", "example.com/path:443", "example.com:0"):
            with self.subTest(value=value):
                with self.assertRaises(EgressAllowlistError):
                    EgressDestination.parse(value)
```

Add Docker tests that `network: allowlisted` is blocked when the allowlist or
proxy binary is absent, while `network: none` remains runnable with the
existing `--network none` command.

- [x] **Step 2: Run the focused tests and verify the expected failure.**

Run:

```bash
uv run --with pytest python -m pytest tests/unit/test_egress_policy.py tests/unit/test_docker_executor.py -q
```

Expected: import/attribute failures for the new typed policy and constructor
arguments, not unrelated test collection errors.

- [x] **Step 3: Implement the typed policy and preflight checks.**

Use `ipaddress` and `net.split`-style parsing in Python. Normalize hostnames to
lowercase, require a port from 1 through 65535, reject wildcard/scheme/path
syntax, and expose a stable comma-separated `values` tuple for the gateway
environment. In `DockerExecutor.can_run`, require a non-empty allowlist,
an absolute executable proxy binary, and reject caller-supplied proxy
environment overrides for allowlisted sessions before any container is made.

- [x] **Step 4: Run the focused tests and verify they pass.**

Run the same pytest command. Expected: all allowlist and Docker unit tests pass.

- [x] **Step 5: Inspect the typed boundary.**

The typed policy and executor changes were reviewed in the working-tree diff;
commit creation is left to the repository owner.

---

### Task 2: Build the local static egress gateway

**Files:**
- Create: `egress-proxy/go.mod`
- Create: `egress-proxy/main.go`
- Create: `egress-proxy/main_test.go`
- Create: `scripts/build-docker-egress-proxy.sh`

**Interfaces:**
- The binary reads `ODESSUS_EGRESS_ALLOWLIST` as comma-separated exact
  destinations and listens on TCP `:8080`.
- It accepts HTTP absolute-form requests and HTTPS `CONNECT` requests.
- It returns a denial for any unlisted destination and refuses resolved
  loopback/private/link-local/multicast/unspecified addresses.
- It uses only Go's standard library and builds with
  `GOOS=linux GOARCH=arm64 CGO_ENABLED=0`.

- [x] **Step 1: Write failing proxy policy tests.**

```go
func TestAllowlistRequiresExactHostAndPort(t *testing.T) {
    policy, err := parseAllowlist("api.example.com:443")
    if err != nil { t.Fatal(err) }
    if !policy.allowed("api.example.com", "443") { t.Fatal("expected exact destination") }
    if policy.allowed("api.example.com", "80") { t.Fatal("unexpected port match") }
    if policy.allowed("other.example.com", "443") { t.Fatal("unexpected host match") }
}

func TestPrivateResolvedAddressesAreRejected(t *testing.T) {
    if isPublicDestination(net.ParseIP("127.0.0.1")) { t.Fatal("loopback accepted") }
    if isPublicDestination(net.ParseIP("10.0.0.1")) { t.Fatal("private address accepted") }
}
```

- [x] **Step 2: Run the proxy tests and verify the expected failure.**

Run:

```bash
(cd egress-proxy && go test ./...)
```

Expected: undefined parser/policy functions.

- [x] **Step 3: Implement the bounded HTTP/CONNECT proxy.**

Parse and normalize the allowlist independently in Go. For each request,
validate the exact host and port, resolve the hostname in the gateway, select
only public global-unicast addresses, and dial with a ten-second timeout. Use
an `http.Server` with bounded header size/read timeout; use `http.Hijacker`
for CONNECT and a custom `http.Transport.DialContext` for absolute-form HTTP.
Do not follow redirects or log request bodies.

- [x] **Step 4: Add the static build script and run Go verification.**

The script writes to `dist/odessus-egress-proxy` by default or the absolute
`ODESSUS_DOCKER_EGRESS_PROXY_OUTPUT` path, and never downloads a module.
Run:

```bash
(cd egress-proxy && go test ./... && go vet ./...)
ODESSUS_DOCKER_EGRESS_PROXY_OUTPUT=/tmp/odessus-egress-proxy scripts/build-docker-egress-proxy.sh
file /tmp/odessus-egress-proxy
```

Expected: tests/vet pass and `file` reports a Linux aarch64 executable.

- [x] **Step 5: Inspect the gateway.**

The gateway and local build script were reviewed with Go tests, vet, static
build, and shell syntax checks; commit creation is left to the repository owner.

---

### Task 3: Wire the internal network and gateway lifecycle into DockerExecutor

**Files:**
- Modify: `server/odessus/docker_executor.py`
- Test: `tests/unit/test_docker_executor.py`

**Interfaces:**
- Allowlisted sessions create an internal network named
  `odessus-<id>-egress`, a gateway named `odessus-<id>-egress-proxy`, and a
  task container using the verified application image digest.
- `close()` removes task, gateway, and network in that order, records
  `cleanup_status = "incomplete"` on any nonzero cleanup command, and remains
  idempotent.
- Evidence records `network_enforcement: "internal_proxy"`, normalized
  `allowlist`, proxy binary digest, gateway name, and external network.

- [x] **Step 1: Write failing lifecycle/evidence tests.**

Extend `FakeRunner` to return successful results for `network create`,
`network connect`, `network rm`, and gateway `create/start/rm`. Assert that an
allowlisted command includes:

```text
--network <odessus-session-egress>
HTTP_PROXY=http://egress-proxy:8080
HTTPS_PROXY=http://egress-proxy:8080
ALL_PROXY=http://egress-proxy:8080
NO_PROXY=
```

Also assert the gateway receives `--internal` network creation, read-only
filesystem, `--cap-drop ALL`, `--security-opt no-new-privileges`, and the
allowlist environment. Add a failing cleanup test where `network rm` returns a
nonzero code and the executor exposes `cleanup_status == "incomplete"`.

- [x] **Step 2: Run the focused tests and verify the expected failure.**

```bash
uv run --with pytest python -m pytest tests/unit/test_docker_executor.py -q
```

Expected: missing allowlisted lifecycle flags/events or constructor behavior.

- [x] **Step 3: Implement gateway/network setup and proxy environment.**

Add checked Docker command execution for setup/cleanup. Keep `network: none`
unchanged. For allowlisted mode, create the internal network, create the
least-privilege gateway from the already verified image, connect it to the
configured external network, start it, then create/run the task container on
the internal network. Mount only the absolute proxy binary read-only.

- [x] **Step 4: Run focused and existing Docker tests.**

```bash
uv run --with pytest python -m pytest tests/unit/test_egress_policy.py tests/unit/test_docker_executor.py -q
```

Expected: all focused Docker tests pass.

- [x] **Step 5: Inspect the Docker lifecycle.**

The internal-network lifecycle, evidence, and cleanup changes were reviewed in
the working-tree diff; commit creation is left to the repository owner.

---

### Task 4: Expose explicit image, allowlist, and local pinning CLI

**Files:**
- Modify: `server/odessus/cli.py`
- Modify: `tests/unit/test_cli.py`
- Modify: `README.md`
- Test: `tests/integration/test_docker_integration.py`

**Interfaces:**
- `odessus run` accepts `--image`, repeatable `--allow-host`, and
  `--egress-proxy-binary`; corresponding environment variables supply defaults.
- `odessus docker pin --image <local-reference>` resolves a local tag/digest to
  a repository digest using the resolved OrbStack prefix and never pulls.
- The integration test is disabled unless the operator supplies the explicit
  image, proxy binary, allowlist, and `ODESSUS_DOCKER_INTEGRATION=1`.

- [x] **Step 1: Write failing CLI and skip-contract tests.**

Assert that `docker pin` returns a JSON pinned reference when
`resolve_docker_image` succeeds, returns exit code 2 without a daemon/image,
and never invokes `docker pull`. Assert that `run` passes the explicit image,
allowlist, and proxy binary to `DockerExecutor`. Add a named skip when the
integration environment is not configured.

- [x] **Step 2: Run the focused CLI tests and verify the expected failure.**

```bash
uv run --with pytest python -m pytest tests/unit/test_cli.py -q
```

Expected: parser/handler/argument propagation failures for the new command.

- [x] **Step 3: Implement the CLI and operator documentation.**

Use `ODESSUS_DOCKER_IMAGE`, `ODESSUS_DOCKER_ALLOW_HOSTS`,
`ODESSUS_DOCKER_EGRESS_PROXY_BINARY`, and
`ODESSUS_DOCKER_EGRESS_EXTERNAL_NETWORK` only as explicit local configuration.
Keep tag-only image execution blocked until `docker pin` yields a digest.
Document the local image materialization and proxy build commands without
running a pull from Odessus.

- [x] **Step 4: Run CLI tests and the disabled integration test.**

```bash
uv run --with pytest python -m pytest tests/unit/test_cli.py tests/integration/test_docker_integration.py -q
```

Expected: focused tests pass and the Docker integration test skips with its
missing-prerequisite reason.

- [x] **Step 5: Inspect the CLI/docs boundary.**

The CLI, integration gate, and operator documentation were reviewed in the
working-tree diff; commit creation is left to the repository owner.

---

### Task 5: Full verification and status update

**Files:**
- Modify: `docs/superpowers/PICKUP.md`
- Modify: `docs/superpowers/roadmap.md`
- Modify: `docs/superpowers/plans/2026-09-16-local-docker-allowlisted-egress-plan.md`

- [x] **Step 1: Run the complete local verification matrix.**

```bash
uv run --with pytest python -m pytest tests -q
(cd egress-proxy && go test ./... && go vet ./...)
(cd guest-agent && go test ./... && go vet ./...)
(cd tui && bun run typecheck && bun test)
bash -n scripts/build-docker-egress-proxy.sh scripts/build-apple-guest-agent.sh scripts/build-apple-virtualization-helper.sh scripts/verify-apple-virtualization-helper.sh
uv lock --check
git diff --check
```

The real Docker integration remains skipped unless the operator explicitly
configures it; no image pull is part of this verification.

- [x] **Step 2: Record verified and unverified boundaries.**

Update the pickup/roadmap text with the exact commands and outcomes. Mark
allowlisted Docker as implementation-ready only when the unit contract passes;
keep real OrbStack network proof pending until the operator supplies a local
image and proxy binary and runs the opt-in test.

- [x] **Step 3: Inspect the final diff and status.**

```bash
git status --short --branch
git diff HEAD~5..HEAD --stat
git diff --check HEAD~5..HEAD
```

- [x] **Step 4: Inspect documentation and final verification evidence.**

Tracking documents now record the implementation, exact verification results,
and the remaining real-runtime prerequisite. Commit creation is left to the
repository owner.

## Final acceptance checklist

- [x] OrbStack is selected through an explicit Docker context without global context mutation.
- [x] Tag-only or absent images are blocked; no session pulls an image.
- [x] An allowlisted task container has only an internal network route to the gateway.
- [x] The gateway permits exact public destinations and rejects unlisted/private targets.
- [x] Proxy bypass environment overrides are rejected and direct external networking is unavailable.
- [x] Evidence records the digest, runtime, allowlist, gateway, and enforcement mode.
- [x] Cleanup is idempotent and failed removal is reported as incomplete.
- [x] Python, Go, and Bun checks pass; real Docker proof is explicitly skipped with its missing-image prerequisite.
- [x] No Apple Virtualization, Firecracker, cloud, or provider-auth scope was added.
- [ ] Real OrbStack proof passes with an operator-materialized image and the opt-in integration test.
