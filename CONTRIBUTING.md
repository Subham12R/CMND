# Contributing to CMND

Thank you for your interest in contributing to **CMND** (*Command center for all your harnesses*)! We welcome bug reports, feature proposals, documentation improvements, and code contributions from the community.

Please read our [Code of Conduct](CODE_OF_CONDUCT.md) and [Security Policy](SECURITY.md) before getting started.

---

## Ways to Contribute

- **Report bugs** using the [Bug Report template](.github/ISSUE_TEMPLATE/bug_report.yml).
- **Suggest features or new harness integrations** using the [Feature Request template](.github/ISSUE_TEMPLATE/feature_request.yml).
- **Improve documentation** across `README.md`, `docs/guides/`, and `docs/reference/`.
- **Submit Pull Requests** for bug fixes, isolation backends, UI polish, or tests.

For large architectural changes or new execution backends, please open an issue first to discuss the design before investing significant implementation time.

---

## Core Design & Security Invariants

CMND supervises coding-agent CLIs across trust boundaries. Every contribution **must** uphold these invariants:

1. **Operator surfaces hold zero policy.** Neither `apps/macos/` nor `apps/tui/` may import agent SDKs, store provider credentials, or authorize host access. Both communicate strictly through the version-1 JSON-lines stdio boundary (`server/cmnd/stdio.py`).
2. **Fail closed — never silently downgrade isolation.** If a requested backend (`docker`, `docker_sandbox`, `apple_virtualization`, `wasmtime`) is unavailable, return an explicit `blocked` / `unavailable` diagnostic rather than falling back to `trusted_host`.
3. **Protect secrets.** Secret-named files (`.env`, `.pem`, private keys) must never be copied into disposable workspaces, never enter Merkle chunk caches, never leak into child environments unless explicitly allowlisted, and always be redacted (`[REDACTED]`) in logs and evidence.
4. **Truthful isolation labels.** Never fabricate container or VM isolation in tests or UI. Unit tests in `tests/unit/` use explicit fakes; real-runtime proofs live in `tests/integration/` and skip honestly when prerequisites are absent.
5. **Preserve tamper-evident evidence.** Any new session or pipeline event must append to the SHA-256 hash chain so `cmnd evidence verify` stays intact.

---

## Development Setup

### Prerequisites

- **Python >= 3.11** and [`uv`](https://docs.astral.sh/uv/)
- **macOS 14+ (Apple Silicon)** + **Xcode / Swift 6** (for `apps/macos/` and `runtimes/apple-vm/`)
- **Bun 1.4+** (for `apps/tui/`)
- **Go 1.22+** (for `runtimes/egress-proxy/` and `runtimes/guest-agent/`)
- **PostgreSQL 17 + `pgvector`** (optional for unit tests; required for running the live control store)

### Clone & Install

```bash
git clone https://github.com/Subham12R/CMND.git
cd CMND
uv sync
uv run cmnd doctor
```

---

## Running Tests

Run the suites relevant to the areas you touch (see [`TEST.md`](TEST.md) for the full matrix):

```bash
# Python control plane unit tests (offline, deterministic)
uv run --with pytest python -m pytest tests/unit -q

# Native macOS app & protocol client (Swift 6)
cd apps/macos && swift test

# OpenTUI terminal shell (TypeScript + Bun)
cd apps/tui && bun run typecheck && bun test

# Apple Virtualization helper (Swift)
cd runtimes/apple-vm && swift test

# Go egress proxy & Linux guest agent
(cd runtimes/egress-proxy && go test ./...) && (cd runtimes/guest-agent && go test ./...)

# Shell script syntax checks
bash -n scripts/*.sh
```

---

## Pull Request Process

1. **Fork & branch** from `master` using a descriptive branch name (e.g., `fix/egress-proxy-timeout`, `feat/custom-harness-presets`, `docs/quick-start`).
2. **Keep PRs focused.** One logical change per PR makes review faster and safer.
3. **Write tests.** Bug fixes should include a regression test; new features should include offline unit tests in `tests/unit/` (or the relevant Swift/Bun/Go test target).
4. **Follow commit conventions.** Use clear [Conventional Commits](https://www.conventionalcommits.org/) prefixes (`feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`).
5. **Complete the PR template** and confirm all affected test suites pass before requesting review.

---

## License

By contributing to CMND, you agree that your contributions will be licensed under the [MIT License](LICENSE).
