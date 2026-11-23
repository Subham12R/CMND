# Security Policy

CMND is a local-first execution and supervision plane for coding-agent CLIs. Security boundaries—policy enforcement, workspace isolation, egress allowlisting, secret redaction, and tamper-evident evidence—are first-class concerns.

## Supported Versions

| Version | Supported |
| --- | --- |
| `master` / `0.1.x` | Yes |

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues.**

Instead, please report them privately using **GitHub Security Advisories**:

1. Go to <https://github.com/Subham12R/CMND/security/advisories/new>
2. Provide a clear description of the vulnerability, reproduction steps, affected component(s), and potential impact.

### What to Expect

- **Acknowledgement:** Within 72 hours of submission.
- **Triage & Assessment:** We will validate the issue, assess severity, and coordinate a fix.
- **Disclosure:** We follow coordinated disclosure and will credit reporters in the advisory/changelog unless anonymity is requested.

## Security Boundaries & Scope

### In Scope
- Policy bypasses or silent isolation downgrades (e.g., falling back to `trusted_host` without explicit operator confirmation)
- Egress proxy bypasses (`runtimes/egress-proxy/`), SSRF to private/loopback/link-local ranges, or wildcard/scheme smuggling
- Secret leakage (`.env`, `.pem`, private keys, or `~/.cmnd/secrets.env` values appearing in workspaces, Merkle caches, logs, or evidence)
- Path traversal in disposable workspace copying, `MerkleTree.rollback()`, or `session_memory.py`
- Hash-chain forgery or verification bypasses in `cmnd evidence verify`
- Stdio JSON-RPC framing/injection flaws (`server/cmnd/stdio.py` or `apps/macos/Sources/CMNDKit/`)

### Out of Scope / Explicit Non-Goals
- **`trusted_host` mode:** Explicitly runs on the local host with the operator's OS user permissions and requires explicit confirmation; it is not a sandbox.
- **Third-party cloud coding CLIs:** CMND enforces local policy, workspaces, and egress boundaries, but cannot guarantee what a third-party cloud LLM provider does with prompts once sent to an allowlisted provider host.
