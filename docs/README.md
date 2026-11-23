# CMND Documentation Hub

Unified index of all operator guides, architectural references, research notes, proofs, and historical design specs.

---

## Top-Level Documents

| Document | Purpose |
| --- | --- |
| [`README.md`](../README.md) | System overview, architecture diagrams, feature flows, quick start, configuration, and known limitations |
| [`FOLDER_STRUCTURE.md`](../FOLDER_STRUCTURE.md) | Directory map covering `apps/`, `server/`, `runtimes/`, `scripts/`, `tests/`, and `docs/` |
| [`TEST.md`](../TEST.md) | Multi-language testing guide, unit vs integration rules, and exact commands across Python, Swift, Bun, and Go |
| [`LICENSE`](../LICENSE) | MIT open-source license |
| [`CONTRIBUTING.md`](../CONTRIBUTING.md) | Contribution workflow, coding standards, and security invariants |
| [`CODE_OF_CONDUCT.md`](../CODE_OF_CONDUCT.md) | Contributor Covenant v2.1 |
| [`SECURITY.md`](../SECURITY.md) | Vulnerability disclosure policy and security scope |
| [`CHANGELOG.md`](../CHANGELOG.md) | Version and release history |

---

## Operator & Integration Guides (`docs/guides/`)

| Guide | Audience | Summary |
| --- | --- | --- |
| [`guides/operator-guide.md`](guides/operator-guide.md) | Operators & developers | Control store setup, launching OpenTUI (`apps/tui/`) or macOS app (`apps/macos/`), trusted-host MVP workflow, and troubleshooting |
| [`guides/agent-contract.md`](guides/agent-contract.md) | Agent CLI integrators | `cmnd schema task` and `cmnd run` JSON contracts, exit codes, secret injection, and hard safety boundaries |
| [`guides/apple-vm-assets.md`](guides/apple-vm-assets.md) | macOS VM operators | Building the signed Swift helper (`runtimes/apple-vm/`), Go guest agent (`runtimes/guest-agent/`), and Ubuntu ARM64 VM assets |

---

## Reference Documentation (`docs/reference/`)

| Document | Summary |
| --- | --- |
| [`reference/glossary.md`](reference/glossary.md) | Canonical definitions for control plane, Merkle memory, error provenance, stage fencing, and isolation labels |
| [`reference/roadmap.md`](reference/roadmap.md) | Completed 2026-11-23 milestones, scope freeze status, hardware decisions, and deferred work table |

---

## Research & Proofs (`docs/research/`, `docs/proof/`)

| Document | Summary |
| --- | --- |
| [`research/multi-cli-supervision-report.md`](research/multi-cli-supervision-report.md) | Problem statement, architecture analysis, evidence classifications, and proposed router-model formalization |
| [`research/submission-summary.md`](research/submission-summary.md) | Research deliverable summary, prior art comparison table (Cursor, herdr, T3 Code, Docker Sandboxes, Codex, Claude Code, OpenCode), and verification checklist |
| [`research/2026-09-19-multi-cli-supervision-competitor-research.md`](research/2026-09-19-multi-cli-supervision-competitor-research.md) | Primary-source survey of Codex, Claude Code, OpenCode, and multi-CLI orchestration patterns |
| [`research/2026-09-02-local-sandbox-backends.md`](research/2026-09-02-local-sandbox-backends.md) | Evaluation of local sandbox and hypervisor boundaries across macOS, Linux, and Windows |
| [`proof/`](proof/) | Recorded Docker allowlisted-egress Claude Code proof (`docker-egress-claude.log` and `docker-egress-claude.typescript`) |

---

## Design Specs, Plans & Phase Records (`docs/superpowers/`)

> **Note:** Specifications and plans record design history and implementation blueprints; inspect [README](../README.md#roadmap-vs-current-build) and [`reference/roadmap.md`](reference/roadmap.md) for current shipped behavior vs deferred work.

- [`superpowers/specs/`](superpowers/specs/) — Architectural specifications (`2026-08-14` through `2026-11-23`)
- [`superpowers/plans/`](superpowers/plans/) — Sequenced implementation plans
- [`superpowers/phases/`](superpowers/phases/) — Phase contracts (`2026-08-27-phase-1-trusted-host-tui-mvp.md`)
- [`superpowers/PICKUP.md`](superpowers/PICKUP.md) — Chronological engineering log
