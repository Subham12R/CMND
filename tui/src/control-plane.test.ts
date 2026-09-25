import { describe, expect, test } from "bun:test"

import {
  approvalActionStateFromResponse,
  approvalsStateFromResponse,
  controlPlaneStateFromResponse,
  extensionActionStateFromResponse,
  extensionsStateFromResponse,
  profileActionStateFromResponse,
  routeStateFromResponse,
  routerModelsStateFromResponse,
  statsStateFromResponse,
  profilesStateFromResponse,
  sessionMutationStateFromResponse,
  sessionOutputStateFromResponse,
  sessionsStateFromResponse,
} from "./control-plane"

describe("control-plane adapter contract", () => {
  test("accepts a versioned ready overview", () => {
    expect(
      controlPlaneStateFromResponse({
        version: 1,
        id: "startup",
        ok: true,
        result: {
          status: "ready",
          active_sessions: 2,
          max_sessions: 4,
          pending_approvals: 1,
        },
      }),
    ).toEqual({
      status: "ready",
      activeSessions: 2,
      maxSessions: 4,
      pendingApprovals: 1,
    })
  })

  test("accepts extension count in versioned stats", () => {
    expect(
      statsStateFromResponse({
        version: 1,
        id: "stats",
        ok: true,
        result: {
          status: "ready",
          active_sessions: 0,
          max_sessions: 4,
          pending_approvals: 0,
          extensions: 2,
          sessions: {},
          mcp: { servers: {}, issues: [] },
          tokens: { out: null, in: null },
          host_backend: {
            mode: null,
            host_system: "Darwin",
            architecture: "arm64",
            ready: null,
            issues: [],
          },
        },
      }),
    ).toMatchObject({ status: "ready", stats: { extensions: 2 } })
  })

  test("accepts shared host backend readiness in an overview", () => {
    expect(
      controlPlaneStateFromResponse({
        version: 1,
        id: "startup",
        ok: true,
        result: {
          status: "ready",
          active_sessions: 0,
          max_sessions: 4,
          pending_approvals: 0,
          host_backend: {
            mode: "hyperv",
            host_system: "Windows",
            architecture: "AMD64",
            ready: false,
            issues: ["Hyper-V is disabled"],
          },
        },
      }),
    ).toEqual({
      status: "ready",
      activeSessions: 0,
      maxSessions: 4,
      pendingApprovals: 0,
      hostBackend: {
        mode: "hyperv",
        hostSystem: "Windows",
        architecture: "AMD64",
        ready: false,
        issues: ["Hyper-V is disabled"],
      },
    })
  })

  test("accepts bounded approval and extension registry documents", () => {
    expect(
      approvalsStateFromResponse({
        version: 1,
        id: "approvals",
        ok: true,
        result: {
          status: "ready",
          approvals: [{
            id: "approval-1",
            session_id: "session-1",
            requesting_agent: "pi",
            capability: "workspace_write",
            scope: { paths: ["src/"] },
            justification: "Update the requested implementation.",
            requested_at: "2026-09-16T10:00:00+00:00",
            expires_at: "2026-09-16T10:05:00+00:00",
            status: "pending",
          }],
        },
      }),
    ).toEqual({
      status: "ready",
      approvals: [{
        id: "approval-1",
        sessionId: "session-1",
        requestingAgent: "pi",
        capability: "workspace_write",
        scope: { paths: ["src/"] },
        justification: "Update the requested implementation.",
        requestedAt: "2026-09-16T10:00:00+00:00",
        expiresAt: "2026-09-16T10:05:00+00:00",
        status: "pending",
      }],
    })
    expect(
      extensionsStateFromResponse({
        version: 1,
        id: "extensions",
        ok: true,
        result: {
          status: "ready",
          extensions: [{
            id: "extension-1",
            name: "fixture skill",
            version: "1.0.0",
            source_path: "/tmp/skill.md",
            kind: "skill",
            content_digest: "a".repeat(64),
            compatible_profile_kinds: ["pi"],
            status: "registered",
          }],
        },
      }),
    ).toEqual({
      status: "ready",
      extensions: [{
        id: "extension-1",
        name: "fixture skill",
        version: "1.0.0",
        sourcePath: "/tmp/skill.md",
        kind: "skill",
        contentDigest: "a".repeat(64),
        compatibleProfileKinds: ["pi"],
        status: "registered",
      }],
    })
    expect(
      approvalActionStateFromResponse(
        {
          version: 1,
          id: "approval-approve-1",
          ok: true,
          result: { status: "ready", decision: "approved", request_id: "approval-1" },
        },
        "approval-approve-1",
      ),
    ).toEqual({ status: "ready", message: "approved" })
  })

  test("accepts the bounded local LM Studio model list", () => {
    expect(
      routerModelsStateFromResponse({
        version: 1,
        id: "router-models",
        ok: true,
        result: {
          status: "ready",
          models: ["router-a", "router-b"],
          active_model: "router-a",
        },
      }),
    ).toEqual({
      status: "ready",
      models: ["router-a", "router-b"],
      activeModel: "router-a",
    })
  })

  test("accepts an advisory LM Studio router decision with a selected profile", () => {
    expect(
      routeStateFromResponse(
        {
          version: 1,
          id: "route-1",
          ok: true,
          result: {
            status: "ready",
            decision: {
              model: "local-router",
              base_url: "http://127.0.0.1:1234/v1",
              recommended_profile_id: "profile-pi",
              ranked_profile_ids: ["profile-pi", "profile-claude"],
              rationale: "Pi is the best fit for this focused change.",
              confidence: 0.87,
              eligible_profile_ids: ["profile-pi", "profile-claude"],
              constraints: ["connected_profiles_only", "router_is_advisory"],
            },
            profile: {
              id: "profile-pi",
              name: "pi",
              executable: "/opt/bin/pi",
              readiness: "connected",
            },
          },
        },
        "route-1",
      ),
    ).toEqual({
      status: "ready",
      decision: {
        model: "local-router",
        baseUrl: "http://127.0.0.1:1234/v1",
        recommendedProfileId: "profile-pi",
        rankedProfileIds: ["profile-pi", "profile-claude"],
        rationale: "Pi is the best fit for this focused change.",
        confidence: 0.87,
        eligibleProfileIds: ["profile-pi", "profile-claude"],
        constraints: ["connected_profiles_only", "router_is_advisory"],
      },
      profile: {
        id: "profile-pi",
        name: "pi",
        executable: "/opt/bin/pi",
        readiness: "connected",
      },
    })
  })

  test("rejects a router response that does not select a connected profile", () => {
    expect(
      routeStateFromResponse(
        {
          version: 1,
          id: "route-1",
          ok: true,
          result: {
            status: "ready",
            decision: {
              model: "local-router",
              base_url: "http://127.0.0.1:1234/v1",
              recommended_profile_id: "profile-pi",
              ranked_profile_ids: ["profile-pi"],
              rationale: "Pi is available.",
              confidence: 0.5,
              eligible_profile_ids: ["profile-pi"],
              constraints: ["connected_profiles_only", "router_is_advisory"],
            },
            profile: {
              id: "profile-pi",
              name: "pi",
              executable: "/opt/bin/pi",
              readiness: "detected",
            },
          },
        },
        "route-1",
      ),
    ).toEqual({
      status: "unavailable",
      reason: "The local control plane returned an invalid router decision.",
    })
  })

  test("accepts discovered profiles without inferring authentication", () => {
    expect(
      profilesStateFromResponse({
        version: 1,
        id: "profiles",
        ok: true,
        result: {
          status: "ready",
          profiles: [{
            id: "profile-pi",
            name: "pi",
            executable: "/opt/bin/pi",
            readiness: "detected",
          }],
        },
      }),
    ).toEqual({
      status: "ready",
      profiles: [{
        id: "profile-pi",
        name: "pi",
        executable: "/opt/bin/pi",
        readiness: "detected",
      }],
    })
  })

  test("accepts a typed managed session and cancellation response", () => {
    const session = {
      id: "session-1",
      profile_id: "profile-pi",
      repository: "/tmp/repository",
      workspace: "/tmp/workspace",
      prompt_digest: "0".repeat(64),
      execution_mode: "trusted_host",
      isolation_mode: "trusted_host",
      state: "running",
      process_id: 4321,
      evidence_directory: "/tmp/evidence",
    }

    expect(
      sessionsStateFromResponse({
        version: 1,
        id: "sessions",
        ok: true,
        result: { status: "ready", sessions: [session] },
      }),
    ).toEqual({
      status: "ready",
      sessions: [{
        id: "session-1",
        profileId: "profile-pi",
        repository: "/tmp/repository",
        promptDigest: "0".repeat(64),
        executionMode: "trusted_host",
        isolationMode: "trusted_host",
        state: "running",
        processId: 4321,
        evidenceDirectory: "/tmp/evidence",
      }],
    })

    expect(
      sessionMutationStateFromResponse(
        {
          version: 1,
          id: "session-cancel-session-1",
          ok: true,
          result: { status: "ready", session: { ...session, state: "cancelled", process_id: null } },
        },
        "session-cancel-session-1",
      ),
    ).toEqual({
      status: "ready",
      session: {
        id: "session-1",
        profileId: "profile-pi",
        repository: "/tmp/repository",
        promptDigest: "0".repeat(64),
        executionMode: "trusted_host",
        isolationMode: "trusted_host",
        state: "cancelled",
        processId: null,
        evidenceDirectory: "/tmp/evidence",
      },
    })
  })

  test("accepts a bounded session output page with a typed cursor", () => {
    expect(
      sessionOutputStateFromResponse(
        {
          version: 1,
          id: "session-output-session-1-1",
          ok: true,
          result: {
            status: "ready",
            session_id: "session-1",
            stdout: "fixture output\\n",
            stderr: "",
            cursor: { stdout: 15, stderr: 0 },
            complete: false,
            output_truncated: false,
          },
        },
        "session-output-session-1-1",
      ),
    ).toEqual({
      status: "ready",
      page: {
        sessionId: "session-1",
        stdout: "fixture output\\n",
        stderr: "",
        cursor: { stdout: 15, stderr: 0 },
        complete: false,
        outputTruncated: false,
      },
    })

    expect(
      sessionOutputStateFromResponse(
        {
          version: 1,
          id: "session-output-session-1-1",
          ok: true,
          result: { status: "ready", session_id: "session-1", stdout: 42 },
        },
        "session-output-session-1-1",
      ),
    ).toEqual({
      status: "unavailable",
      reason: "The local control plane returned invalid session output.",
    })

    expect(
      sessionOutputStateFromResponse(
        {
          version: 1,
          id: "session-output-session-1-1",
          ok: true,
          result: { status: "blocked", reason: "managed session not found" },
        },
        "session-output-session-1-1",
      ),
    ).toEqual({ status: "blocked", reason: "managed session not found" })
  })

  test("accepts a completed profile action only with a typed profile", () => {
    expect(
      profileActionStateFromResponse(
        {
          version: 1,
          id: "profile-action-probe-profile-pi",
          ok: true,
          result: {
            status: "ready",
            profile: {
              id: "profile-pi",
              name: "pi",
              executable: "/opt/bin/pi",
              readiness: "executable_ready",
            },
          },
        },
        "profile-action-probe-profile-pi",
      ),
    ).toEqual({
      status: "ready",
      profile: {
        id: "profile-pi",
        name: "pi",
        executable: "/opt/bin/pi",
        readiness: "executable_ready",
      },
    })
  })

  test("fails closed for adapter errors and malformed ready data", () => {
    expect(
      controlPlaneStateFromResponse({
        version: 1,
        id: "startup",
        ok: false,
        error: { code: "adapter_failure", message: "store unavailable" },
      }),
    ).toEqual({ status: "unavailable", reason: "store unavailable" })

    expect(
      controlPlaneStateFromResponse({
        version: 1,
        id: "startup",
        ok: true,
        result: { status: "ready", active_sessions: "2" },
      }),
    ).toEqual({
      status: "unavailable",
      reason: "The local control plane returned an invalid overview.",
    })
  })
})
