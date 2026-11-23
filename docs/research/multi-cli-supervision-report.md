# Odessus: A Unified Supervision Harness for User-Owned Coding-Agent CLIs

## Abstract

Coding-agent command-line interfaces (CLIs) make repository work faster, but each tool normally owns its own interaction model, permissions, execution environment, and execution record. This fragmentation makes it difficult for an operator to use several agents consistently while retaining a reliable answer to four questions: which tool performed an action, under what permissions, in which environment, and with what evidence. Odessus is proposed as a local supervision harness that brings already installed and locally authenticated coding-agent CLIs into one operator-controlled plane. Its central concept is a router model that recommends an appropriate agent profile and execution target for a typed task, while deterministic policy remains the authority that validates requests, enforces non-negotiable constraints, creates disposable workspaces, records evidence, and blocks unsafe work.

The current repository implements a substantial part of the supervisory foundation: local CLI profiles, trusted-host session control, deterministic execution-backend routing, disposable repository copies, PostgreSQL-backed local state, evidence capture, and a terminal operator interface. The model-assisted cross-CLI router remains future work. This distinction is central to the report: Odessus is not presented as a replacement model, a cloud agent platform, or a claim that every agent action can already be intercepted. It is a control plane designed to make heterogeneous local agent use observable, governable, and progressively more enforceable.

**Keywords:** coding agents, multi-agent orchestration, CLI supervision, policy enforcement, local execution, router model, evidence, sandboxing

## 1. Introduction

The practical problem is no longer whether a developer can run a coding agent. Many teams and individual developers can install several such tools, each optimized for somewhat different workflows. The harder problem is supervising them as a coherent operating environment. A developer may want one tool for focused code changes, another for broad investigation, and a third for an organization-specific workflow. Without a common harness, tool choice, workspace handling, approvals, runtime strength, cancellation, and audit evidence become inconsistent.

Odessus addresses this operational gap. Rather than replacing a user’s existing agent CLI or taking custody of its provider authentication, it registers a local executable as a profile and supervises the work it performs. The system’s design places an operator-owned control plane between a task request and execution. This makes agent choice a governed decision instead of an informal habit.

## 2. Problem Statement

Existing coding-agent CLIs are typically configured and run independently. This creates five connected difficulties:

1. **Fragmented tool control.** There is no common place to discover, connect, launch, observe, and cancel work across a user’s chosen CLIs.
2. **Inconsistent execution strength.** A task may run on the host, in a container, or in a virtual machine, but that distinction is often not represented in a common operational record.
3. **Weak supervisory evidence.** Tool-specific transcripts do not necessarily provide a standardized decision, workspace, runtime, cleanup, and outcome trail.
4. **Unclear approval boundaries.** A human needs a consistent way to approve sensitive or capability-expanding actions without assuming that every third-party CLI can already be technically intercepted.
5. **Unprincipled tool selection.** Users choose an agent manually even when task requirements, repository characteristics, cost constraints, and safety requirements could support a transparent recommendation.

The goal is therefore not to build another general-purpose coding model. It is to build the layer that supervises a user’s existing agent tools and routes each task to a suitable tool and runtime under explicit policy.

## 3. Idea and Research Objectives

Odessus is a **singular local harness for multiple user-owned coding-agent CLIs**. A registered profile describes an executable, version command, tokenized launch template, and readiness state; it intentionally contains no provider credential values. The current design already discovers known CLI names and supports an operator-selected custom executable.[3](#references)

The proposed router model adds a recommendation layer above these profiles. It would evaluate a normalized task description, repository profile, available local backends, an agent’s declared capabilities, policy constraints, and observed outcomes. Its output is a ranked recommendation—not permission to execute. Deterministic policy and explicit operator approval remain authoritative.

This report addresses the following questions:

- How can several local coding-agent CLIs be introduced into one supervision plane without centralizing their credentials?
- How should a router model recommend an agent and runtime without bypassing deterministic safety policy?
- What evidence is required to make a supervised session understandable and reproducible?
- Which parts of this architecture are implemented, and which remain proposed or environment-gated?

## 4. Research Method and Evidence Classification

This report uses two evidence streams. First, it examines the Odessus repository: implementation modules, interface contracts, specifications, operator documentation, and test organization. Second, it compares selected competitor capabilities against their first-party documentation retrieved on 19 September 2026. It does not infer market share, pricing, benchmark performance, security effectiveness, or production adoption from either evidence stream.

Every substantial claim is classified as one of the following:

| Classification | Meaning in this report |
| --- | --- |
| Implemented | Supported by current repository source, documented interface, or test evidence |
| Environment-gated | Code exists, but a real proof depends on host assets, local runtime availability, or hardware |
| Specified | Defined in project specifications but not necessarily demonstrated as a complete implementation |
| Proposed | A future router-model or supervision capability; not described as shipped |

This approach is deliberately conservative. It prevents a design document from turning a routing concept into an implementation claim or an opt-in runtime proof into a universal result.

## 5. Core Analysis and Implementation Flow

The proposed operating flow separates recommendation, enforcement, and execution. This separation prevents a router model from becoming an unaccountable policy engine.

```mermaid
flowchart LR
    A[Operator task] --> B[Normalize task requirements]
    B --> C[Router model: rank eligible CLI profiles]
    C --> D[Deterministic policy validation]
    D -->|Blocked| E[Explain denial or request approval]
    D -->|Allowed| F[Select execution target]
    F --> G[Create disposable workspace]
    G --> H[Launch selected local CLI]
    H --> I[Capture bounded output and events]
    I --> J[Persist decision, result, cleanup evidence]
    J --> K[Operator TUI: observe, approve, cancel]
```

**Figure 1. Proposed supervised multi-CLI execution flow.** The router recommends; deterministic policy decides; the selected CLI performs work only within the chosen session boundary.

In the present implementation, the deterministic policy already routes typed requirements to an execution tier and backend. Read-only, network-disabled work can select Wasmtime; ordinary native work can prefer Docker when available; high-sensitivity work requires a strong virtual-machine boundary; and a connected local CLI can run only as an explicitly acknowledged `trusted_host` session.[4](#references) A router that selects *which CLI profile* should receive the task is not yet implemented and must be reported as proposed work.

## 6. Technical Approach and Stack

| Layer | Current approach | Responsibility |
| --- | --- | --- |
| Control plane | Python 3.11+ package | Policy, sessions, profiles, workspaces, approvals, and evidence |
| Control store | Native PostgreSQL with pgvector over Unix sockets | Durable local profiles, sessions, and approval records; vectors are not an authorization mechanism |
| Agent integration | Local executable profiles and tokenized argument vectors | Connect user-owned CLIs without storing provider credentials |
| Runtime routing | Wasmtime, Docker/OrbStack, Apple Virtualization; Firecracker retained for later Linux/KVM use | Match task requirements to a truthful execution boundary |
| Apple VM support | Signed Swift Virtualization.framework helper plus Linux ARM64 Go guest agent | Local per-session VM execution on supported Apple hardware |
| Network control | Internal Docker network with a per-session allowlisted egress proxy | Enforce exact permitted destinations when the required proof assets exist |
| Operator interface | Bun, React, and OpenTUI | Profile, session, approval, output, and cancellation views through local stdio |

The control plane communicates with the terminal interface through a bounded local stdio contract rather than a TCP listener. This preserves a small local attack surface and lets a future desktop interface reuse the same supervisory interface rather than duplicating policy.[3](#references)

## 7. Detailed Architecture

### 6.1 Agent Profiles and Unified Harnessing

An `AgentCliProfile` represents an operator-selected executable. It validates absolute executable paths, a version probe, and a tokenized launch template with only `{prompt}` and `{workspace}` placeholders. This avoids shell-string interpolation and keeps the profile separate from provider credentials.[4](#references) The profile is the correct integration seam for multiple CLIs because every selected tool can be launched through a common session lifecycle.

### 6.2 Router Model: Proposed Recommendation Layer

The router model should not directly launch processes. It should instead return a decision record containing a ranked profile list, a recommended execution target, its evidence, confidence, constraints applied, and fallback choices. An initial version should be rule- and score-based before introducing learned routing. Useful inputs include task capabilities, language and repository signals, profile availability, recent verified outcomes, required isolation, user preference, and cost or latency budgets.

The router’s output must be constrained in three ways:

1. It may select only connected profiles and locally ready backends.
2. It may not weaken a required isolation level or override a hard policy denial.
3. It must persist a human-readable rationale so an operator can override, refine, or audit a recommendation.

Over time, pgvector may support similarity retrieval over approved, privacy-preserving task summaries or session outcomes. The project documentation explicitly reserves embeddings for later retrieval and states that vector search must never affect authorization.[2](#references)

### 6.3 Deterministic Policy and Runtime Selection

The implemented policy engine is the enforcement boundary. It validates duration and memory ceilings, network mode, sensitivity, filesystem access, shell/native-process requirements, compiler/package-install requirements, and agent-CLI use. It blocks unrestricted networking and refuses to silently fall back from a required strong boundary to a weaker one.[5](#references)

For example, high-sensitivity work selects Apple Virtualization, Firecracker, or Hyper-V only when an available strong virtual-machine backend exists; otherwise it is blocked. This means router-model quality can improve usability, but it cannot trade safety for a convenient recommendation.

### 6.4 Sessions, Workspaces, and Evidence

Each managed session receives a copied workspace rather than direct work in the original checkout. A session has a lifecycle, bounded output, timeout/cancellation behavior, cleanup status, and an evidence directory. The public agent-integration contract records the selected tier/backend, isolation mode, reasons, result, unchanged-original status, cleanup status, and evidence paths.[2](#references)

This evidence is more than logging. It connects a supervision decision to its actual execution context and makes later review possible: which agent profile ran, what policy decided, whether approval was required, which backend executed, and whether cleanup completed.

### 6.5 Human Supervision and Trust Boundaries

Trusted-host sessions are intentionally labeled as broad host trust rather than isolation. They require a connected profile and an explicit acknowledgement; high-sensitivity work, non-host-default network modes, and Odessus secret injection are hard-blocked in this mode.[5](#references) Capability requests and approval grants are typed, scoped, expiring, and one-use in the design. However, enforcement of a third-party CLI’s internal tool actions remains future work until Odessus-mediated brokered tools exist.[3](#references)

## 8. Implementation Status and Validation

| Capability | Status | Evidence boundary |
| --- | --- | --- |
| Local profile discovery, probing, and connection | Implemented | Profile/control-plane implementation and unit tests |
| Trusted-host session launch, observation, cancellation, and evidence | Implemented | Local control-plane and OpenTUI flow |
| Deterministic backend routing | Implemented | Policy module and task/session tests |
| Wasmtime bounded inspection | Ready | Local probe documented in README |
| Docker isolated execution with allowlisted egress | Implemented; real proof opt-in | Requires a local digest-pinned image and proxy binary |
| Apple Virtualization executor | Implemented; real proof opt-in | Requires signed helper, ARM64 guest assets, kernel, and root filesystem |
| Firecracker execution | Deferred | Requires a genuine Linux/KVM host |
| Model-assisted multi-CLI router | Proposed | No router-model implementation is present in the repository |
| Brokered, technically enforceable child capabilities | Deferred | Current approval protocol is cooperative for external CLIs |

The repository includes fast unit tests and environment-gated integration tests. This is appropriate for runtimes whose safety properties depend on host assets, Docker availability, or hardware virtualization. A report should not convert an opt-in integration path into an unconditional production result.[1](#references)

## 9. Competitor Analysis and Market Research

Odessus should be compared by capability category rather than by marketing labels. This is important because individual agent products already expose meaningful safety and execution controls: Codex documents local sandbox and approval modes; Claude Code documents permissions, local sessions, and structured output; and OpenCode documents provider/model selection, permission rules, session export, and local operation.[7](#references) [8](#references) [9](#references) The research-supported claim is therefore not that these tools lack sandboxing, permissions, or audit-adjacent records. It is that their documented controls remain specific to their own runtimes rather than a neutral harness that supervises separately installed tools under one cross-tool policy and evidence model.

Odessus’s proposed router model consequently ranks eligible **CLI profiles** and execution targets. It is not presented as a replacement for a provider’s internal model selection, and it cannot authorize an action that deterministic policy has blocked.

The comparison can be expressed by capability category:

| Category | Typical strength | Gap addressed by Odessus |
| --- | --- | --- |
| Individual coding-agent CLI | Strong interaction loop for one provider/tool | Does not inherently supervise several user-chosen CLIs through one session and evidence model |
| Cloud agent sandbox | Managed remote execution and operational convenience | May move repository execution and execution secrets to provider infrastructure |
| Local container or VM sandbox | Stronger execution boundary | Usually does not decide which agent CLI should act, collect unified profile/session evidence, or offer a cross-tool approval model |
| Workflow orchestrator | Task sequencing across systems | Often lacks repository-specific isolation selection and coding-agent lifecycle supervision |

Odessus’s potential position is therefore a **control and routing plane**, not a better base model. Its differentiation depends on making multi-CLI registration, explainable agent selection, policy enforcement, truthful isolation, and evidence work together locally. Specific pricing, adoption, and market-size claims require a separate, current market-research study; they are not inferred from this repository or the product documentation reviewed here.

## 10. Limitations and Risks

The central technical risk is overclaiming what supervision means. A trusted-host child process remains a broad trust grant; a cooperative approval protocol is not equivalent to intercepting arbitrary internal tool calls. A router model can be biased by incomplete outcome data, may favor a familiar tool over a better one, and must not derive authority from historical success. It therefore needs clear operator overrides, comparable evaluation datasets, abstention when confidence is low, and no ability to bypass deterministic policy.

Platform readiness is also conditional. Docker allowlisted egress requires the documented image/proxy prerequisites, Apple VM execution requires local guest assets, and Firecracker is deferred until a suitable Linux/KVM host exists.[1](#references) Finally, local execution reduces the execution-data-plane exposure but does not make connected model inference local; prompts and responses still travel to the selected provider according to that provider’s product model.[6](#references)

## 11. Future Steps and Implementations

1. Define an `AgentCapabilityProfile` and an explainable router-decision schema.
2. Start with deterministic scoring and operator-approved routing feedback before training or tuning any learned model.
3. Create a held-out evaluation set of task types, safety requirements, repositories, and acceptable tool/runtime choices.
4. Add explicit operator override capture and post-session outcome feedback without storing sensitive prompt contents unnecessarily.
5. Implement brokered capability adapters so approvals become technically enforceable for mediated actions.
6. Complete real Apple VM and Docker egress integration proofs; add platform-specific Windows and Linux supervisor designs.
7. Introduce retrieval only for approved historical summaries, maintaining the rule that retrieval never authorizes an action.
8. Add a desktop interface only after the stdio control-plane interface remains stable.

## 12. Conclusion

Odessus is best understood as the missing supervisory layer around a user’s existing coding-agent CLI tools. Its strategic idea is not to compete with those agents at the model layer, but to provide a singular local harness that can register them, select between them transparently, execute them under truthful runtime boundaries, and preserve evidence of every governed session.

The current codebase already establishes the prerequisite control-plane foundations: profiles, deterministic policy, workspace isolation, local state, evidence, and an operator interface. The router model is the next major research and implementation step. By keeping recommendation separate from enforcement, Odessus can support more intelligent multi-CLI use without allowing a model to silently redefine safety policy.

## References

1. [Odessus README](../../README.md).
2. [Odessus Agent Integration Contract](../guides/agent-contract.md).
3. [Trusted-Host TUI Control Plane MVP Specification](../superpowers/specs/2026-08-27-trusted-host-control-plane-mvp.md).
4. [Core Models](../../server/odessus/models.py).
5. [Deterministic Policy Engine](../../server/odessus/policy.py).
6. [Research: Local-Only Sandbox Backends](2026-09-02-local-sandbox-backends.md).
7. OpenAI, [Agent Approvals and Security for Codex](https://developers.openai.com/codex/agent-approvals-security) and [Codex Sandbox](https://developers.openai.com/codex/sandboxing).
8. Anthropic, [Claude Code Permissions](https://code.claude.com/docs/en/permissions), [CLI Reference](https://code.claude.com/docs/en/cli-usage), and [Self-Hosted Environments](https://code.claude.com/docs/en/self-hosted-environments).
9. OpenCode, [Introduction](https://opencode.ai/docs/), [Models](https://opencode.ai/docs/models), [Permissions](https://opencode.ai/docs/permissions), and [CLI](https://opencode.ai/docs/cli).

## Appendix A. Proposed Router Decision Record

```text
RouterDecision
  task_id: UUID
  eligible_profiles: ranked AgentCliProfile references
  recommended_profile: profile reference | null
  recommended_backend: wasmtime | docker | apple_virtualization | ... | null
  rationale: structured factors and human-readable explanation
  confidence: bounded score or abstain
  policy_constraints: immutable requirements considered
  alternatives: ranked fallback choices
  operator_override: optional selected profile/backend and reason
  outcome_link: session evidence reference after completion
```

The record is deliberately advisory. The policy engine validates the final task and may block it even when the router recommends a profile or backend.
