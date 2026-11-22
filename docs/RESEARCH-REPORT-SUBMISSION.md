# Odessus — Research Report Submission

**Project:** Odessus — a local supervision and execution plane for user-owned coding-agent CLIs
**Report:** [Odessus: A Unified Supervision Harness for User-Owned Coding-Agent CLIs](Odessus-Unified-Multi-CLI-Supervision-Research-Report.md)
**Repository:** [README](../README.md)
**Event / track:** _<fill in event name, track, and submission ID>_
**Team:** _<fill in names, roles, and contact>_
**Date:** _<fill in>_

## One-line pitch

Odessus is a local control plane that registers already installed and authenticated coding-agent CLIs (Claude Code, Codex, OpenCode, Gemini, and custom binaries), routes each typed task to a truthful execution boundary under deterministic policy, and writes one shared, hash-chained evidence record per session.

## What we are providing

| Deliverable | What it is | Where |
| --- | --- | --- |
| Research report | Problem statement, design, competitor analysis, honest implementation status, limitations, and future work | [Report](Odessus-Unified-Multi-CLI-Supervision-Research-Report.md) |
| Supervisor control plane | Profiles, sessions, deterministic policy, disposable workspaces, cancellation, approvals, evidence | [`server/odessus/`](../server/odessus) |
| Agent integration contract | Two stable commands (`schema task`, `run`), one JSON response, documented exit codes, secret handling | [Agent contract](agents.md) |
| Execution backends | Wasmtime, Docker (OrbStack-first), Docker Sandboxes (`sbx`), Apple Virtualization.framework; Firecracker retained but unrouted | [`*_executor.py`](../server/odessus) |
| Unified evidence | `decision.json`, `events.jsonl` (hash-chained), `result.json`, `git_context.json`, `changes.json`; artifact SHA-256 pinning and `evidence verify` | [`evidence.py`](../server/odessus/evidence.py) |
| Merkle change index | Domain-separated SHA-256 tree, subtree-only diffing, simhash seeding, content-addressed chunking, possession filtering; records paths and hashes, never contents | [`merkle.py`](../server/odessus/merkle.py) |
| Git / PR context | Read-only base, merge-base, dirty state, and PR-stack resolution; no remote URLs recorded | [`git_context.py`](../server/odessus/git_context.py) |
| Operator surfaces | OpenTUI terminal app and a native SwiftUI macOS app over the same versioned stdio adapter | [`tui/`](../tui), [`odessus-app/`](../odessus-app) |
| Design and research trail | Specs, plans, roadmap, competitor research, and the sandbox/merkle/PR/herdr design record | [`docs/superpowers/`](superpowers), [`docs/research/`](research) |
| Tests | Fast deterministic unit tests plus environment-gated real-runtime integration proofs | [`tests/`](../tests) |

## What we followed (prior art and how we used it)

We read primary sources and open repositories, then implemented the ideas we could verify. We did not decompile vendor binaries and we did not copy third-party code.

| Source | Link | What we took | What we did not take |
| --- | --- | --- | --- |
| Cursor — “Securely indexing large codebases” | <https://cursor.com/blog/secure-codebase-indexing> | Merkle tree over file and directory hashes, subtree-descending sync, embedding cache keyed by chunk content, simhash to seed a similar index, proof-of-possession filtering | Their server-side index, embeddings service, or proprietary implementation; our index is local and content-free in evidence |
| herdr — terminal workspace manager | <https://herdr.dev/>, [socket API](https://herdr.dev/tui/docs/socket-api/), [GitHub](https://github.com/herdrdev/herdr) | Agent status vocabulary (`idle`, `working`, `blocked`, `done`, `unknown`), `worktree.create`, `workspace.report_metadata`, `pane.report_agent`, persistent-server idea | Any herdr code; interop is CLI/socket-only and optional, never a dependency |
| T3 Code | <https://github.com/pingdotgg/t3code>, <https://t3.codes> | Server-owns-everything model, event-sourced orchestration, hidden-ref checkpoints, post-run PR sync, multi-PR stack links | Embedding T3 or its provider processes; Odessus keeps its own control plane |
| Docker Sandboxes (`sbx`) | <https://docs.docker.com/ai/sandboxes/>, [architecture](https://docs.docker.com/ai/sandboxes/architecture/) | Per-session microVM isolation, host-side credential-injecting proxy, global deny-by-default network policy, clone vs. direct mount | Cloud sandboxes and any mutation of the operator's global `sbx` policy |
| OpenAI Codex | [Approvals & security](https://developers.openai.com/codex/agent-approvals-security), [Sandbox](https://developers.openai.com/codex/sandboxing) | Sandbox modes, approval-policy separation, local-first posture as a comparison baseline | Treating Codex's internal controls as a cross-CLI supervisor |
| Anthropic Claude Code | [Permissions](https://code.claude.com/docs/en/permissions), [CLI reference](https://code.claude.com/docs/en/cli-usage), [Self-hosted environments](https://code.claude.com/docs/en/self-hosted-environments) | Permission vocabulary, structured output, resumable sessions, local-vs-cloud distinction | Assuming Claude Code permissions govern other CLIs |
| OpenCode | [Docs](https://opencode.ai/docs/), [Models](https://opencode.ai/docs/models), [Permissions](https://opencode.ai/docs/permissions), [CLI](https://opencode.ai/docs/cli) | Provider/model breadth, `allow`/`ask`/`deny` rules, local server and session export as integration seams | Presenting provider selection inside one tool as cross-CLI routing |
| Wasmtime | <https://wasmtime.dev> | Bounded, network-disabled analysis tier | — |
| Apple Virtualization.framework | <https://developer.apple.com/documentation/virtualization> | Local ARM64 Linux VM boundary via a signed Swift helper and a Go guest agent | — |
| PostgreSQL + pgvector | <https://github.com/pgvector/pgvector> | Durable local control store; vectors reserved for later retrieval, never authorization | — |

The full source-by-source record, including what was read in full versus only inspected, is in [the sandboxes/indexing/PR/herdr design](superpowers/specs/2026-11-13-sandboxes-indexing-pr-aware-supervision-design.md) and [the competitor research note](research/2026-09-19-multi-cli-supervision-competitor-research.md).

## How the ideas map to our implementation

| Idea | Implementation |
| --- | --- |
| One harness for many CLIs | `AgentCliProfile` validates an absolute executable, a version probe, and a tokenized launch template containing only `{prompt}` and `{workspace}`; no provider credentials are stored. |
| Recommendation is not authorization | Deterministic policy validates limits, network, sensitivity, filesystem, shell/native-process, and agent-CLI requirements; a model-assisted router is explicitly **proposed**, not shipped. |
| Truthful isolation | Every session is labelled with the backend that actually ran (`wasmtime`, `docker`, `docker_sandbox`, `apple_virtualization`, `trusted_host`); an unavailable backend blocks instead of silently downgrading. |
| Merkle indexing | File leaf = SHA-256 of content; directory = hash over `(kind, name, child)` with `F`/`D`/`L` domain tags; `diff()` descends only into changed directories; secrets are excluded by default but hashed when change evidence requires it. |
| PR-aware sessions | A session binds to its start commit and merge base (`--base`, `origin/HEAD`, `main`, `master`), and can resolve a stacked-PR order without contacting a remote during normal operation. |
| Shared evidence | `events.jsonl` is hash-chained and pins artifact SHA-256 values; `odessus evidence verify <session>` detects edits, reorders, and deletions. |
| Optional herdr interop | Planned status mapping: `queued`/`running` → `working`, `approval_pending` → `blocked`, `completed` → `done`, failures → `done` with a failure token; a herdr pane is always reported as `trusted_host`. |

## How to verify

```bash
uv sync
uv run odessus doctor
uv run odessus docker doctor --json
uv run odessus schema task
uv run odessus run --repository . --task tests/fixtures/tasks/read_only.json --json
uv run odessus evidence verify <session-directory>
uv run pytest
```

The report distinguishes four evidence classes so a design document is never mistaken for a shipped feature:

| Class | Meaning |
| --- | --- |
| Implemented | Supported by current source, documented interface, or tests |
| Environment-gated | Code exists; a real proof needs host assets, a runtime, or hardware |
| Specified | Defined in a spec but not necessarily complete |
| Proposed | Future work, not claimed as shipped |

## Honest status

Implemented today: profile discovery/probe/connect, trusted-host sessions, deterministic backend routing, Wasmtime inspection, Merkle change evidence, git/PR context, PostgreSQL-backed local state, evidence verification, the OpenTUI operator surface, and the SwiftUI macOS app harness.

Environment-gated: real Docker allowlisted-egress proof (needs a digest-pinned image and proxy binary), Apple Virtualization proof (needs a signed helper and ARM64 guest assets), and Docker Sandboxes (needs `sbx` plus a verified global policy).

Proposed or deferred: the model-assisted multi-CLI router, brokered capabilities that are technically enforceable for third-party CLIs, durable daemon sessions, the herdr status bridge, and Windows Hyper-V/WSL2 execution. Firecracker is retired from routing.

## Limitations

- A `trusted_host` session is a broad host-trust grant, not isolation.
- Approvals for third-party CLIs are cooperative until Odessus-mediated brokered tools exist.
- Local execution reduces execution-data-plane exposure but does not make model inference local; prompts still go to the selected provider.
- Retrieval and embeddings never authorize an action.

## References

1. [Odessus README](../README.md)
2. [Odessus Agent Integration Contract](agents.md)
3. [Research report](Odessus-Unified-Multi-CLI-Supervision-Research-Report.md)
4. [Sandboxes, Merkle indexing, PR-aware sessions, herdr interop](superpowers/specs/2026-11-13-sandboxes-indexing-pr-aware-supervision-design.md)
5. [Multi-CLI supervision competitor research](research/2026-09-19-multi-cli-supervision-competitor-research.md)
6. [Local-only sandbox backends research](research/2026-09-02-local-sandbox-backends.md)
7. [Cursor — Securely indexing large codebases](https://cursor.com/blog/secure-codebase-indexing)
8. [herdr](https://herdr.dev/) and [herdr socket API](https://herdr.dev/tui/docs/socket-api/)
9. [T3 Code](https://github.com/pingdotgg/t3code)
10. [Docker Sandboxes](https://docs.docker.com/ai/sandboxes/)
11. [OpenAI Codex approvals & security](https://developers.openai.com/codex/agent-approvals-security)
12. [Claude Code permissions](https://code.claude.com/docs/en/permissions)
13. [OpenCode documentation](https://opencode.ai/docs/)
