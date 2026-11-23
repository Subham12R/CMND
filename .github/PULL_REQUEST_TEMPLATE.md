## Summary

<!-- Describe what this PR changes and why. Link related issues if applicable. -->

## Type of Change

- [ ] Bug fix
- [ ] New feature
- [ ] Refactor / chore
- [ ] Documentation

## Security & Invariants Checklist

- [ ] Operator surfaces (`apps/macos/`, `apps/tui/`) hold zero policy logic and no provider credentials
- [ ] Unavailable backends fail closed (no silent downgrade to `trusted_host`)
- [ ] Secrets (`.env`, `.pem`, `~/.cmnd/secrets.env`) are excluded from workspaces/Merkle caches and redacted from logs/evidence
- [ ] Evidence hash chain (`cmnd evidence verify`) remains intact

## Verification

<!-- Check all suites you ran and note any skipped environment-gated tests. -->

- [ ] `uv run --with pytest python -m pytest tests/unit -q`
- [ ] `cd apps/macos && swift test`
- [ ] `cd apps/tui && bun run typecheck && bun test`
- [ ] `cd runtimes/apple-vm && swift test`
- [ ] `(cd runtimes/egress-proxy && go test ./...) && (cd runtimes/guest-agent && go test ./...)`
- [ ] `bash -n scripts/*.sh`
