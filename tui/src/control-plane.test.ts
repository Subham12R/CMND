import { describe, expect, test } from "bun:test"

import {
  controlPlaneStateFromResponse,
  profileActionStateFromResponse,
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
