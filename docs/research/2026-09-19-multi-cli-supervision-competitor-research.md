# Research: Multi-CLI supervision harness and router-model comparison

**Date:** 2026-09-19  
**Question:** What do first-party sources establish about Codex CLI, Claude Code, and OpenCode in relation to local execution, approvals/policy, credentials, session evidence, and routing—and where would Odessus add a distinct control-plane role?

## Answer in brief

Codex CLI, Claude Code, and OpenCode each provide meaningful controls within their own agent runtime: local or non-interactive operation, configurable models or providers, and permission mechanisms. OpenCode additionally spans many LLM providers and documents local models. Those facts do **not** establish that any one of them is a neutral supervisor that discovers, selects, and governs separately installed Codex, Claude Code, OpenCode, and custom CLIs under one cross-tool policy and evidence model.

Odessus should therefore be described as a proposed **local supervisory harness**, not as a replacement for those tools. A router model may recommend an eligible CLI and runtime, but deterministic Odessus policy must validate the selection, capability grant, execution backend, and human-approval requirements. The router is advisory; it is not the authorization authority.

This note reports documented facts only. It does not claim market share, pricing, adoption, benchmark superiority, or that any competing tool lacks all logging/auditing capability.

## Comparison-ready facts

| Capability | Codex CLI | Claude Code | OpenCode | Odessus report position |
| --- | --- | --- | --- | --- |
| Primary scope | Coding agent with OS-enforced local sandbox modes and approval policies. | Coding-agent CLI with local terminal/IDE sessions, tool permissions, and optional cloud/self-hosted environments. | Open-source coding agent with terminal, desktop, IDE, HTTP-server, and CLI surfaces. | Proposed/partially implemented tool-agnostic session supervisor for already-installed CLIs. |
| Local execution | Local CLI uses an OS-enforced sandbox; network is off by default and writes are normally scoped to the workspace. | Terminal and IDE sessions run on the developer machine; cloud sessions are distinct. | CLI/TUI runs locally; headless HTTP server defaults to localhost. | Local-first backend selection; report actual backend/isolation level truthfully. |
| Permissions and policy | `read-only`, `workspace-write`, `danger-full-access`; `on-request` and `never`; user or automatic review for eligible requests. | Fine-grained allow/ask/deny rules, permission modes, managed policies, and a non-interactive permission-prompt tool. | Action rules resolve to `allow`, `ask`, or `deny`; `--auto` preserves explicit denies. | Normalize supervisor-owned policy, session limits, and approval records across compatible CLIs; do not claim enforcement of arbitrary child-CLI internals without an adapter/executor. |
| Credentials | Reviewed security pages document sandbox/approval controls, not a tool-neutral external vault. | Reviewed sources document local/managed settings, not an external multi-CLI vault. | Connected provider credentials are stored in OpenCode local auth data. | Target design invokes already-authenticated CLI profiles and does not store provider credentials. |
| Session records / automation | Local sandbox inspection commands and configuration are documented. | Resumable sessions plus JSON/stream-JSON print-mode output. | Sessions, JSON export with optional sanitization, local logs/data, CLI, and a headless OpenAPI server. | Cross-tool evidence is a design goal: decision, executor/isolation truth, workspace lifecycle, approval, bounded output, and cleanup. Do not call it tamper-proof without a separately verified integrity design. |
| Model/provider selection or routing | Reviewed pages document model/configuration and safety controls, not routing among independently installed agent CLIs. | `--model` selects a session model; self-hosted cloud environments route Claude Code cloud sessions to organization-owned compute. | 75+ providers and local models; config uses `provider/model`, and agents can use configured models. | Router model is proposed to choose among *eligible* CLI profiles/backends. It is not authorization and is not yet a shipped cross-CLI learned-routing feature. |

## Primary-source findings

### 1. Codex CLI: local OS sandbox plus approval policy

OpenAI documents Codex local operation as an OS-enforced sandbox, normally bounded to the workspace, with network access off by default. It distinguishes the technical sandbox boundary from approval policy. The documented local modes are `read-only`, `workspace-write`, and `danger-full-access`; commonly documented approval policies include `on-request` and `never`. The reviewer for eligible interactive requests can be the user or `auto_review`.

This supports a precise comparison: Codex provides safety controls *for Codex's own execution*. The cited sources do not claim it manages a distinct Claude Code or OpenCode process under a shared cross-tool policy/evidence plane.

Sources:

- OpenAI, [Agent approvals & security](https://developers.openai.com/codex/agent-approvals-security) — local OS-enforced sandbox, default network posture, sandbox/approval distinction, and platform implementations.
- OpenAI, [Sandbox](https://developers.openai.com/codex/sandboxing) — sandbox modes, approval policies, reviewer choices, and configuration boundaries.

### 2. Claude Code: local sessions, fine-grained tool controls, and cloud/self-hosted separation

Anthropic documents fine-grained permissions, permission modes, and managed policies for Claude Code. Its CLI exposes `--allowedTools`, `--permission-mode`, and, in non-interactive operation, a `--permission-prompt-tool`; it also supports structured `json` and `stream-json` output in print mode and resumable sessions. These make Claude Code integrable into a harness, but its documented permission system is a Claude Code control system rather than an external multi-CLI one.

Anthropic separately documents terminal/IDE sessions as executing on the developer's own machine, while cloud sessions execute somewhere else by default and may be directed to an organization-operated self-hosted environment. This supports Odessus's local-first framing: execution backend selection should remain explicit rather than inferred from the selected agent brand.

Sources:

- Anthropic, [Configure permissions](https://code.claude.com/docs/en/permissions) — fine-grained rules, modes, and managed policies.
- Anthropic, [CLI reference](https://code.claude.com/docs/en/cli-usage) — permission, structured-output, non-interactive, session, and restricted-mode flags.
- Anthropic, [Self-hosted environments](https://code.claude.com/docs/en/self-hosted-environments) — local terminal/IDE versus cloud/self-hosted session location.
- Anthropic, [Settings files and precedence](https://code.claude.com/docs/en/settings) — local and managed settings scopes.

### 3. OpenCode: broad provider/model configuration inside one coding-agent runtime

OpenCode describes itself as an open-source coding agent available through a terminal UI, desktop application, or IDE extension. Its model documentation says it supports 75+ LLM providers and local models, and uses `provider_id/model_id` configuration. This is broad **provider/model configurability within OpenCode**. It should not be presented as proof of a learned router across separately installed Codex, Claude Code, and other agent CLIs.

OpenCode's permission configuration assigns actions `allow`, `ask`, or `deny`, including granular tool-input patterns. `--auto` automatically approves requests that are not explicitly denied. It also documents a localhost-by-default headless server with an OpenAPI endpoint, programmatic CLI use, local session management, and JSON session export with optional sanitization. These are useful integration seams and audit-adjacent artifacts, but the cited documentation does not establish a centralized, tool-agnostic evidence store or a supervisor of external coding-agent CLIs.

The provider documentation indicates that connected provider credentials are stored in OpenCode's local data. This gives Odessus a clear credential-boundary distinction: Odessus can invoke a user-owned, already-authenticated profile without becoming a new provider credential store.

Sources:

- OpenCode, [Introduction](https://opencode.ai/docs/) — product surfaces and open-source positioning.
- OpenCode, [Models](https://opencode.ai/docs/models) — provider/local-model support and model selection.
- OpenCode, [Permissions](https://opencode.ai/docs/permissions) — `allow`/`ask`/`deny`, granular rules, and auto approval.
- OpenCode, [CLI](https://opencode.ai/docs/cli) — programmatic CLI use, model/agent flags, sessions, export, and auto mode.
- OpenCode, [Server](https://opencode.ai/docs/server) — headless local HTTP/OpenAPI server and optional basic authentication.
- OpenCode, [Configuration](https://opencode.ai/docs/config) — managed configuration precedence.
- OpenCode, [Providers](https://opencode.ai/docs/providers) — provider connection and credential handling.

## Implications for the Odessus report

### Differentiated problem statement

Developer teams can own multiple capable coding-agent CLIs, yet their execution boundaries, approvals, workspace handling, evidence formats, and credentials are tool-specific. Switching tools or models does not by itself create a common supervisory plane. The research-supported problem is therefore **coordination and governance fragmentation**, not that current agent CLIs have no permissions or sandboxing.

### Proposed solution framing

> Odessus is a local control plane that registers an operator's separately authenticated coding-agent CLIs and launches eligible work through a common session lifecycle. A router model can recommend an agent profile and execution backend according to task fit, while deterministic policy remains the authority for capabilities, isolation selection, approval, cancellation, and recorded evidence.

Three boundaries must remain explicit:

1. **Router versus policy:** the router chooses only from profiles/backends that deterministic policy has made eligible. It cannot approve a denied capability or downgrade an unavailable isolation requirement.
2. **Harness versus agent CLI:** connected CLIs keep provider-specific behavior and authentication. Odessus supervises launch, workspace, limits, and compatible approval/evidence protocols; it does not magically enforce unknown internal tool calls.
3. **Control plane versus credential vault:** the target design holds profile metadata and evidence, not provider secrets. The operator completes provider-specific authentication in the existing CLI.

### Evidence and evaluation claims that remain appropriate

The report may evaluate whether a prototype can: discover and explicitly connect a local CLI profile; reject ineligible router recommendations; create a disposable workspace; run a compatible session through a declared backend; retain bounded/redacted evidence; and preserve the original checkout. It should label the multi-CLI router itself as **proposed** until repository implementation and tests demonstrate it.

## Odessus repository alignment (not competitor evidence)

Current repository specifications describe Odessus as a local execution and supervision plane that separates deterministic policy, evidence, disposable workspaces, and runtime selection from the agent CLI. The trusted-host control-plane specification names profile discovery for Pi, OpenCode, Codex, Claude, and a custom executable; it says existing CLI authentication stays with the operator/provider tooling and acknowledges that arbitrary third-party CLI internal tool calls cannot yet be fully enforced. The runtime-routing design establishes deterministic backend selection and a no-silent-downgrade rule.

Accordingly, call the following **implemented or specified only as repository evidence supports it**:

| Odessus capability | Careful status for the report |
| --- | --- |
| Generic local profile discovery / connected CLI profile | Implemented/Phase-1 scope, subject to the project’s documented readiness and acceptance status. |
| Unified CLI supervision lifecycle | Partially implemented for the trusted-host control plane; compatible external-CLI enforcement remains cooperative/limited. |
| Central approval queue | Specified/partially implemented; do not say every third-party tool call is intercepted. |
| Cross-tool router model that learns/selects Codex vs Claude Code vs OpenCode | Proposed future design unless a later implementation, test, and evidence record is added. |
| Deterministic policy authority, disposable workspace, and truthful executor evidence | Core repository architecture; actual backend availability remains environment-dependent. |

Repository sources:

- [Odessus README](../../README.md)
- [Trusted-host control-plane MVP specification](../superpowers/specs/2026-08-27-trusted-host-control-plane-mvp.md)
- [Runtime routing MVP design](../superpowers/specs/2026-08-14-odessus-runtime-routing-design.md)

## Research limitations

- Sources were retrieved on 2026-09-19 and vendor documentation can change.
- This is a capability comparison, not an independent security assessment of any tool.
- No market-size, adoption, pricing, performance, or security-effectiveness claims were researched here; these need separately sourced market research before inclusion.
- Absence of a capability in the cited pages is not evidence that it does not exist elsewhere.
