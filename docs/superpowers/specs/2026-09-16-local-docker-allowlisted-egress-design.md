# Local Docker Allowlisted Egress Design

**Date:** 2026-09-16
**Status:** Approved implementation scope
**Parent:** `2026-08-24-container-tier-and-remote-firecracker-addendum.md`

## Goal

Allow an Odessus Docker session running through the local OrbStack context to
reach only explicitly named `host:port` destinations, without treating
OrbStack's normal bridge networking or proxy environment variables as a
security boundary.

## Decisions

1. The default allowlist is empty. A session with `network: allowlisted` must
   provide at least one exact destination; no provider or package endpoint is
   guessed.
2. Images, proxy binaries, and allowlist entries are operator-owned inputs.
   Odessus never pulls an image, changes the global Docker context, changes
   OrbStack settings, or downloads a proxy.
3. The task container attaches only to a Docker user-defined `--internal`
   network. It has no direct external network route.
4. A per-session egress gateway container attaches to that internal network
   and the configured external Docker network (default: `bridge`). The gateway
   runs a static, read-only, non-privileged proxy binary mounted from an
   operator-provided absolute path.
5. The gateway accepts HTTP absolute-form requests and HTTPS `CONNECT`, and
   allows only exact normalized `host:port` entries. It resolves destinations
   in the gateway, rejects loopback/private/link-local/multicast/unspecified
   addresses, and never follows redirects itself.
6. The task receives `HTTP_PROXY`, `HTTPS_PROXY`, and `ALL_PROXY` pointing at
   the gateway alias, with `NO_PROXY` empty. A direct connection therefore has
   no external route; proxy use is required for network access.
7. If the network, gateway, proxy binary, image, or allowlist cannot be
   validated, the session is blocked or fails visibly. It never downgrades to
   unrestricted networking or a host process.

## CLI and configuration contract

`odessus run` accepts:

```text
--image <repository@sha256:digest>
--allow-host <host:port>       # repeatable; only for network: allowlisted
--egress-proxy-binary <path>   # absolute Linux guest-compatible static binary
```

The corresponding environment defaults are:

```text
ODESSUS_DOCKER_IMAGE
ODESSUS_DOCKER_ALLOW_HOSTS      # comma-separated host:port values
ODESSUS_DOCKER_EGRESS_PROXY_BINARY
ODESSUS_DOCKER_EGRESS_EXTERNAL_NETWORK  # default: bridge
```

CLI values override their environment counterparts. A tag-only application
image remains rejected. `odessus docker pin --image <local-tag-or-digest>`
resolves a locally materialized image to its immutable repository digest and
never pulls it.

The proxy binary is built locally with the checked-in script:

```bash
scripts/build-docker-egress-proxy.sh
```

The output is ignored build state and is not committed.

## Lifecycle and evidence

For `network: allowlisted`, the Docker executor creates names derived from the
session:

```text
odessus-<id>-egress       internal network
odessus-<id>-egress-proxy gateway container
odessus-<id>              task container
```

The gateway is created from the same already-verified digest-pinned image as
the task, with the static proxy mounted read-only, a read-only root filesystem,
`--cap-drop ALL`, and `--security-opt no-new-privileges`. It is connected to
`bridge` only after it is attached to the internal network.

Evidence records at least:

```json
{
  "network": "allowlisted",
  "network_enforcement": "internal_proxy",
  "allowlist": ["api.example.test:443"],
  "proxy": "egress-proxy",
  "external_network": "bridge",
  "proxy_binary_sha256": "sha256:…",
  "image_digest": "sha256:…",
  "runtime": "orbstack"
}
```

Cleanup removes the task container, gateway, and internal network. Any failed
removal sets `cleanup_status: incomplete`; a successful execution is then
reported as blocked/incomplete rather than clean.

## Failure boundaries

- Empty or malformed allowlist: blocked before container creation.
- Missing/non-executable proxy binary: blocked before container creation.
- Tag-only or locally absent image: blocked before container creation.
- Network/gateway creation or startup failure: failed with a bounded reason.
- Proxy destination outside the exact allowlist: rejected by the gateway.
- Resolved private or non-global destination: rejected by the gateway.
- Proxy/task cleanup failure: visible incomplete cleanup.

## Testing and proof

Unit tests cover allowlist parsing, exact host/port matching, private-address
rejection, CLI propagation, internal-network/gateway argv, proxy environment,
cleanup failure, digest pinning, and fail-closed missing configuration.

The opt-in Docker integration test runs only when the operator supplies a
local digest-pinned image, the static proxy binary, and
`ODESSUS_DOCKER_INTEGRATION=1`. It proves an allowed HTTPS request, rejects an
unlisted destination, records OrbStack/internal-proxy evidence, and verifies
workspace/hash/container/network cleanup. It never pulls an image.

## Non-goals

- No OrbStack global configuration mutation.
- No claim that OrbStack's built-in proxy is an allowlist.
- No wildcard destinations, CIDR allowlists, host networking, or direct bridge
  access for the task container.
- No automatic provider authentication, cloud sandbox, SSH, Firecracker, or
  Apple Virtualization changes.
- No general-purpose transparent firewall for arbitrary host processes.
