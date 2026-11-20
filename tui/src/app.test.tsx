import { afterEach, describe, expect, test } from "bun:test"
import { KeyCodes, type TestRendererSetup } from "@opentui/core/testing"
import { testRender } from "@opentui/react/test-utils"
import "opentui-spinner/react"
import { act } from "react"

import { App } from "./app"
import type { RouterState } from "./control-plane"

let setup: TestRendererSetup | undefined

afterEach(async () => {
  await act(async () => {
    setup?.renderer.destroy()
  })
  setup = undefined
})

const readyPlane = {
  status: "ready" as const,
  activeSessions: 0,
  maxSessions: 4,
  pendingApprovals: 0,
}

function press(key: string): void {
  act(() => {
    setup?.mockInput.pressKey(key)
  })
}

async function settle(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 20))
  await act(async () => {
    await setup?.renderOnce()
  })
}

async function frame(): Promise<string> {
  await act(async () => {
    await setup?.renderOnce()
  })
  return setup?.captureCharFrame() ?? ""
}

async function mouseAt(
  event: "move" | "down",
  needle: string,
): Promise<void> {
  const lines = (setup?.captureCharFrame() ?? "").split("\n")
  const y = lines.findIndex((line) => line.includes(needle))
  const x = (y >= 0 ? lines[y].indexOf(needle) : 0) + 1
  await act(async () => {
    if (event === "move") {
      await setup?.mockMouse.moveTo(x, y)
    } else {
      await setup?.mockMouse.click(x, y)
    }
  })
  await act(async () => {
    await setup?.renderOnce()
  })
}

function openPalette(): void {
  press("/")
  // Flush so the home input unmounts and palette keys route globally,
  // mirroring the gap between real keystrokes.
  void frame()
}

async function typeIntoPalette(text: string): Promise<void> {
  for (const char of text) {
    press(char)
  }
  await act(async () => {
    await setup?.renderOnce()
  })
}

describe("App", () => {
  test("renders the focused session harness", async () => {
    setup = await testRender(
      <App
        controlPlane={{
          status: "ready",
          activeSessions: 2,
          maxSessions: 4,
          pendingApprovals: 1,
          extensions: 2,
        }}
        profiles={{
          status: "ready",
          profiles: [
            { id: "profile-pi", name: "pi", executable: "/opt/bin/pi", readiness: "connected" },
            { id: "profile-claude", name: "claude", executable: "/opt/bin/claude", readiness: "unavailable" },
          ],
        }}
        sessions={{ status: "ready", sessions: [] }}
        repository="/tmp/repository"
      />,
      { width: 120, height: 32 },
    )

    const frameText = await frame()

    expect(frameText).toContain("Odessus")
    expect(frameText).toContain("LOCAL / READY")
    expect(frameText).toContain("Ask what to build, fix, or check.")
    expect(frameText).toContain("Each message becomes a supervised local turn.")
    expect(frameText).toContain("Trust")
    expect(frameText).toContain("confirmation required")
    expect(frameText).toContain("Agents")
    expect(frameText).toContain("•")
    expect(frameText).toContain("2 active · 4 capacity")
    expect(frameText).toContain("/ commands")
    expect(frameText).not.toContain("F1")
    expect(frameText).not.toContain("F2")
  })

  test("slash commands navigate between operator views", async () => {
    setup = await testRender(<App controlPlane={readyPlane} />, { width: 120, height: 32 })

    openPalette()
    await typeIntoPalette("overview")
    press(KeyCodes.RETURN)
    await settle()
    expect(await frame()).toContain("Capacity")

    openPalette()
    await typeIntoPalette("session")
    press(KeyCodes.RETURN)
    await settle()
    expect(await frame()).toContain("Ask what to build, fix, or check.")
  })

  test("renders live stats on the Overview tab", async () => {
    setup = await testRender(
      <App
        controlPlane={{
          status: "ready",
          activeSessions: 2,
          maxSessions: 4,
          pendingApprovals: 1,
        }}
        stats={{
          status: "ready",
          stats: {
            activeSessions: 2,
            maxSessions: 4,
            pendingApprovals: 1,
            sessions: { running: 1, completed: 1 },
            mcpServers: { claude: 3, codex: 2, pi: 1 },
            tokens: { out: null, in: null },
            hostBackend: {
              mode: "apple_virtualization",
              hostSystem: "Darwin",
              architecture: "arm64",
              ready: false,
              issues: [],
            },
          },
        }}
      />,
      { width: 120, height: 32 },
    )

    openPalette()
    await typeIntoPalette("overview")
    press(KeyCodes.RETURN)
    const frameText = await frame()

    expect(frameText).toContain("MCP (configured)")
    expect(frameText).toContain("claude 3")
    expect(frameText).toContain("Out —")
    expect(frameText).toContain("1 running")
  })

  test("renders an explicit fail-closed state when the control plane is unavailable", async () => {
    setup = await testRender(
      <App controlPlane={{ status: "unavailable", reason: "stdio handshake failed" }} />,
      { width: 120, height: 32 },
    )

    const frameText = await frame()

    expect(frameText).toContain("Odessus")
    expect(frameText).toContain("Session controls unavailable")
    expect(frameText).toContain("stdio handshake")
    expect(frameText).toContain("failed")
    expect(frameText).toContain("closed until the")
    expect(frameText).toContain("local control plane")
  })

  test("wires probe and connect actions through the profile boundary via the palette", async () => {
    const actions: string[] = []
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{
          status: "ready",
          profiles: [{
            id: "profile-pi",
            name: "pi",
            executable: "/opt/bin/pi",
            readiness: "detected",
          }],
        }}
        onProfileAction={async (profileId, action) => {
          actions.push(`${profileId}:${action}`)
          return {
            status: "ready" as const,
            profile: {
              id: profileId,
              name: "pi",
              executable: "/opt/bin/pi",
              readiness: action === "probe" ? "executable_ready" as const : "connected" as const,
            },
          }
        }}
      />,
      { width: 120, height: 32 },
    )

    openPalette()
    await typeIntoPalette("profiles")
    press(KeyCodes.RETURN)
    await settle()
    expect(await frame()).toContain("Agent CLI profiles")

    press("p")
    await settle()
    expect(actions).toEqual(["profile-pi:probe"])
    expect(await frame()).toContain("executable_ready")

    press("c")
    await settle()
    expect(actions).toEqual(["profile-pi:probe", "profile-pi:connect"])
    expect(await frame()).toContain("connected")
  })

  test("renders the real approval queue and dispatches one-use decisions", async () => {
    const decisions: string[] = []
    setup = await testRender(
      <App
        controlPlane={{ ...readyPlane, pendingApprovals: 1 }}
        approvals={{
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
        }}
        onApprovalDecision={async (requestId, decision, reason) => {
          decisions.push(`${requestId}:${decision}:${reason}`)
          return { status: "ready" as const, message: "approved" }
        }}
      />,
      { width: 120, height: 32 },
    )

    openPalette()
    await typeIntoPalette("approvals")
    press(KeyCodes.RETURN)
    await settle()
    expect(await frame()).toContain("Update the requested implementation.")
    press("a")
    await settle()
    expect(decisions).toEqual(["approval-1:approve:approved for the displayed scope"])
    expect(await frame()).toContain("Approval approved.")
  })

  test("registers an explicit local extension manifest path", async () => {
    const paths: string[] = []
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        extensions={{ status: "ready", extensions: [] }}
        onExtensionRegister={async (manifestPath) => {
          paths.push(manifestPath)
          return { status: "ready" as const, message: "fixture skill registered" }
        }}
      />,
      { width: 120, height: 32 },
    )

    openPalette()
    await typeIntoPalette("extensions")
    press(KeyCodes.RETURN)
    await settle()
    press("r")
    await settle()
    await act(async () => {
      await setup?.mockInput.typeText("/tmp/manifest.json")
      setup?.mockInput.pressEnter()
      await setup?.renderOnce()
    })
    await settle()
    expect(paths).toEqual(["/tmp/manifest.json"])
    expect(await frame()).toContain("Extension fixture skill registered.")
  })

  test("registers a custom executable with a prompt-bearing argv template", async () => {
    const profiles: string[] = []
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{ status: "ready", profiles: [] }}
        onCustomProfile={async (path, launchArgs) => {
          profiles.push(`${path}:${launchArgs.join(",")}`)
          return {
            status: "ready" as const,
            profile: {
              id: "custom-1",
              name: "custom-agent",
              executable: path,
              readiness: "detected" as const,
            },
          }
        }}
      />,
      { width: 120, height: 32 },
    )

    openPalette()
    await typeIntoPalette("profiles")
    press(KeyCodes.RETURN)
    await settle()
    press("r")
    await act(async () => {
      await setup?.mockInput.typeText("/tmp/custom-agent")
      setup?.mockInput.pressEnter()
      await setup?.renderOnce()
    })
    await settle()
    await act(async () => {
      await setup?.mockInput.typeText("--print {prompt}")
      setup?.mockInput.pressEnter()
      await setup?.renderOnce()
    })
    await settle()
    expect(profiles).toEqual(["/tmp/custom-agent:--print,{prompt}"])
    expect(await frame()).toContain("custom-agent")
  })

  test("requires slash trust confirmation for launch and wires cancellation", async () => {
    const launches: string[] = []
    const cancellations: string[] = []
    const session = {
      id: "session-1",
      profileId: "profile-pi",
      repository: "/tmp/repository",
      promptDigest: "0".repeat(64),
      executionMode: "trusted_host" as const,
      isolationMode: "trusted_host" as const,
      state: "running" as const,
      processId: 4321,
      evidenceDirectory: "/tmp/evidence",
    }
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{
          status: "ready",
          profiles: [{
            id: "profile-pi",
            name: "pi",
            executable: "/opt/bin/pi",
            readiness: "connected",
          }],
        }}
        sessions={{ status: "ready", sessions: [] }}
        repository="/tmp/repository"
        onSessionLaunch={async (request) => {
          launches.push(`${request.profileId}:${request.prompt}:${request.trustedHostConfirmation}`)
          return { status: "ready" as const, session }
        }}
        onSessionCancel={async (sessionId) => {
          cancellations.push(sessionId)
          return {
            status: "ready" as const,
            session: { ...session, state: "cancelled" as const, processId: null },
          }
        }}
      />,
      { width: 120, height: 32 },
    )

    await act(async () => {
      await setup?.renderOnce()
      await setup?.mockInput.typeText("run fixture")
      setup?.mockInput.pressEnter()
      await setup?.renderOnce()
    })
    expect(launches).toEqual([])
    expect(await frame()).toContain("Type /trust")

    openPalette()
    await typeIntoPalette("trust")
    press(KeyCodes.RETURN)
    await settle()
    expect(launches).toEqual(["profile-pi:run fixture:true"])
    expect(await frame()).toContain("Session running")
    expect(await frame()).toContain("trusted host acknowledged")

    openPalette()
    await typeIntoPalette("cancel")
    press(KeyCodes.RETURN)
    await settle()
    expect(cancellations).toEqual(["session-1"])
    expect(await frame()).toContain("Session cancelled")
  })

  test("clears the composer after accepting a turn even when launch fails", async () => {
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{
          status: "ready",
          profiles: [{ id: "profile-pi", name: "pi", executable: "/opt/bin/pi", readiness: "connected" }],
        }}
        sessions={{ status: "ready", sessions: [] }}
        onSessionLaunch={async () => ({
          status: "unavailable" as const,
          reason: "fixture launch failure",
        })}
      />,
      { width: 120, height: 32 },
    )

    openPalette()
    await typeIntoPalette("trust")
    press(KeyCodes.RETURN)
    await settle()
    await act(async () => {
      await setup?.mockInput.typeText("run fixture")
      setup?.mockInput.pressEnter()
      await setup?.renderOnce()
    })
    await settle()

    const failedFrame = await frame()
    expect(failedFrame.split("run fixture").length - 1).toBe(1)
    expect(failedFrame).toContain("fixture launch failure")
  })

  test("routes a task through LM Studio before launching the recommended CLI", async () => {
    const routes: string[] = []
    const launches: string[] = []
    const session = {
      id: "session-routed",
      profileId: "profile-claude",
      repository: "/tmp/repository",
      promptDigest: "0".repeat(64),
      executionMode: "trusted_host" as const,
      isolationMode: "trusted_host" as const,
      state: "running" as const,
      processId: 4321,
      evidenceDirectory: "/tmp/evidence",
    }
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{
          status: "ready",
          profiles: [
            { id: "profile-pi", name: "pi", executable: "/opt/bin/pi", readiness: "connected" },
            { id: "profile-claude", name: "claude", executable: "/opt/bin/claude", readiness: "connected" },
          ],
        }}
        sessions={{ status: "ready", sessions: [] }}
        repository="/tmp/repository"
        onRoute={async (_repository, prompt) => {
          routes.push(prompt)
          return {
            status: "ready" as const,
            decision: {
              model: "local-router",
              baseUrl: "http://127.0.0.1:1234/v1",
              recommendedProfileId: "profile-claude",
              rankedProfileIds: ["profile-claude", "profile-pi"],
              rationale: "Claude is best for this repository task.",
              confidence: 0.91,
              eligibleProfileIds: ["profile-pi", "profile-claude"],
              constraints: ["connected_profiles_only", "router_is_advisory"],
            },
            profile: {
              id: "profile-claude",
              name: "claude",
              executable: "/opt/bin/claude",
              readiness: "connected" as const,
            },
          }
        }}
        onSessionLaunch={async (request) => {
          launches.push(`${request.profileId}:${request.prompt}:${request.routerDecision?.model}`)
          return { status: "ready" as const, session }
        }}
      />,
      { width: 120, height: 32 },
    )

    await act(async () => {
      await setup?.renderOnce()
      await setup?.mockInput.typeText("run fixture")
      setup?.mockInput.pressEnter()
      await setup?.renderOnce()
    })
    expect(routes).toEqual([])

    openPalette()
    await typeIntoPalette("trust")
    press(KeyCodes.RETURN)
    await settle()

    expect(routes).toEqual(["run fixture"])
    expect(launches).toEqual(["profile-claude:run fixture:local-router"])
    const routedFrame = await frame()
    expect(routedFrame).toContain("Router suggests claude")
    expect(routedFrame.split("Router suggests claude").length - 1).toBe(1)
    expect(routedFrame).toContain("Router model · local-router · CLI model not reported")
  })

  test("renders the LM Studio routing progress row once", async () => {
    let resolveRoute!: (result: RouterState) => void
    const pendingRoute = new Promise<RouterState>((resolve) => {
      resolveRoute = resolve
    })
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{
          status: "ready",
          profiles: [{ id: "profile-pi", name: "pi", executable: "/opt/bin/pi", readiness: "connected" }],
        }}
        sessions={{ status: "ready", sessions: [] }}
        onRoute={() => pendingRoute}
        onSessionLaunch={async () => {
          throw new Error("launch should wait for routing")
        }}
      />,
      { width: 120, height: 32 },
    )

    await act(async () => {
      await setup?.mockInput.typeText("run fixture")
      setup?.mockInput.pressEnter()
      await setup?.renderOnce()
    })
    openPalette()
    await typeIntoPalette("trust")
    press(KeyCodes.RETURN)
    await new Promise((resolve) => setTimeout(resolve, 10))
    const routingFrame = await frame()
    expect(routingFrame.split("Routing with LM Studio…").length - 1).toBe(1)

    resolveRoute({ status: "unavailable", reason: "fixture complete" })
    await settle()
  })

  test("cycles the selected LM Studio router model from the palette", async () => {
    const routedModels: Array<string | undefined> = []
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{
          status: "ready",
          profiles: [{ id: "profile-pi", name: "pi", executable: "/opt/bin/pi", readiness: "connected" }],
        }}
        routerModels={{
          status: "ready",
          models: ["router-a", "router-b"],
          activeModel: "router-a",
        }}
        sessions={{ status: "ready", sessions: [] }}
        onRoute={async (_repository, _prompt, model) => {
          routedModels.push(model)
          return { status: "unavailable", reason: "fixture complete" }
        }}
        onSessionLaunch={async () => {
          throw new Error("launch should not run after a failed route")
        }}
      />,
      { width: 120, height: 32 },
    )

    expect(await frame()).toContain("Model · router-a")
    openPalette()
    await typeIntoPalette("router-model")
    press(KeyCodes.RETURN)
    await settle()
    expect(await frame()).toContain("Model · router-b")

    openPalette()
    await typeIntoPalette("trust")
    press(KeyCodes.RETURN)
    await settle()
    await act(async () => {
      await setup?.mockInput.typeText("run with router b")
      setup?.mockInput.pressEnter()
      await setup?.renderOnce()
    })
    await settle()
    expect(routedModels).toEqual(["router-b"])
  })

  test("explicit profile selection bypasses advisory routing for that turn", async () => {
    const routes: string[] = []
    const launches: string[] = []
    const session = {
      id: "session-manual",
      profileId: "profile-claude",
      repository: "/tmp/repository",
      promptDigest: "0".repeat(64),
      executionMode: "trusted_host" as const,
      isolationMode: "trusted_host" as const,
      state: "running" as const,
      processId: 4321,
      evidenceDirectory: "/tmp/evidence",
    }
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{
          status: "ready",
          profiles: [
            { id: "profile-pi", name: "pi", executable: "/opt/bin/pi", readiness: "connected" },
            { id: "profile-claude", name: "claude", executable: "/opt/bin/claude", readiness: "connected" },
          ],
        }}
        sessions={{ status: "ready", sessions: [] }}
        onRoute={async (_repository, prompt) => {
          routes.push(prompt)
          return {
            status: "ready" as const,
            decision: {
              model: "local-router",
              baseUrl: "http://127.0.0.1:1234/v1",
              recommendedProfileId: "profile-pi",
              rankedProfileIds: ["profile-pi", "profile-claude"],
              rationale: "Pi was recommended.",
              confidence: 0.6,
              eligibleProfileIds: ["profile-pi", "profile-claude"],
              constraints: ["connected_profiles_only", "router_is_advisory"],
            },
            profile: {
              id: "profile-pi",
              name: "pi",
              executable: "/opt/bin/pi",
              readiness: "connected" as const,
            },
          }
        }}
        onSessionLaunch={async (request) => {
          launches.push(`${request.profileId}:${request.prompt}`)
          return { status: "ready" as const, session }
        }}
      />,
      { width: 120, height: 32 },
    )

    openPalette()
    await typeIntoPalette("profile-select")
    press(KeyCodes.RETURN)
    await settle()
    openPalette()
    await typeIntoPalette("trust")
    press(KeyCodes.RETURN)
    await settle()
    await act(async () => {
      await setup?.mockInput.typeText("run with claude")
      setup?.mockInput.pressEnter()
      await setup?.renderOnce()
    })
    await settle()

    expect(routes).toEqual([])
    expect(launches).toEqual(["profile-claude:run with claude"])
  })

  test("renders selected session detail and refreshes bounded output", async () => {
    const outputCalls: string[] = []
    const session = {
      id: "session-1",
      profileId: "profile-pi",
      repository: "/tmp/repository",
      promptDigest: "0".repeat(64),
      executionMode: "trusted_host" as const,
      isolationMode: "trusted_host" as const,
      state: "running" as const,
      processId: 4321,
      evidenceDirectory: "/tmp/evidence",
    }
    setup = await testRender(
      <App
        controlPlane={{ ...readyPlane, activeSessions: 1 }}
        sessions={{ status: "ready", sessions: [session] }}
        onSessionOutput={async (sessionId, cursor) => {
          outputCalls.push(`${sessionId}:${cursor.stdout}:${cursor.stderr}`)
          return {
            status: "ready" as const,
            page: {
              sessionId,
              stdout: "fixture live output\n",
              stderr: "",
              cursor: { stdout: 20, stderr: 0 },
              complete: false,
              outputTruncated: false,
            },
          }
        }}
      />,
      { width: 120, height: 32 },
    )

    const immediateFrame = await frame()
    await settle()
    const frameText = await frame()

    expect(immediateFrame).toContain("Managed session")

    expect(outputCalls[0]).toBe("session-1:0:0")
    expect(frameText).toContain("Managed session")
    expect(frameText).toContain("profile-pi · running")
    expect(frameText).toContain("trusted_host")
    expect(frameText).toContain("RESULT · 1 line")
    expect(frameText).toContain("fixture live output")
    expect(frameText).toContain("Evidence · /tmp/")
  })

  test("shows the selected session output in the home scrollbox", async () => {
    const session = {
      id: "session-1",
      profileId: "profile-pi",
      repository: "/tmp/repository",
      promptDigest: "0".repeat(64),
      executionMode: "trusted_host" as const,
      isolationMode: "trusted_host" as const,
      state: "running" as const,
      processId: 4321,
      evidenceDirectory: "/tmp/evidence",
    }
    setup = await testRender(
      <App
        controlPlane={{ ...readyPlane, activeSessions: 1 }}
        sessions={{ status: "ready", sessions: [session] }}
        onSessionOutput={async () => ({
          status: "ready" as const,
          page: {
            sessionId: session.id,
            stdout: "home live output\n",
            stderr: "",
            cursor: { stdout: 18, stderr: 0 },
            complete: false,
            outputTruncated: false,
          },
        })}
      />,
      { width: 120, height: 32 },
    )

    await settle()
    const frameText = await frame()

    expect(frameText).toContain("profile-pi · running")
    expect(frameText).toContain("home live output")
    expect(frameText).toContain("trusted_host")
  })

  test("renders multiline CLI output as result and diagnostics sections", async () => {
    const session = {
      id: "session-1",
      profileId: "profile-pi",
      repository: "/tmp/repository",
      promptDigest: "0".repeat(64),
      executionMode: "trusted_host" as const,
      isolationMode: "trusted_host" as const,
      state: "completed" as const,
      processId: null,
      evidenceDirectory: "/tmp/evidence",
    }
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        sessions={{ status: "ready", sessions: [session] }}
        onSessionOutput={async () => ({
          status: "ready" as const,
          page: {
            sessionId: session.id,
            stdout: "Workspace: /tmp/workspace\nREADME.md exists.\n",
            stderr: "Reading additional input from stdin...\nWarning: diagnostics\n",
            cursor: { stdout: 41, stderr: 59 },
            complete: true,
            outputTruncated: false,
          },
        })}
      />,
      { width: 120, height: 32 },
    )

    await settle()
    const frameText = await frame()

    expect(frameText).toContain("RESULT · 2 lines")
    expect(frameText).toContain("Workspace: /tmp/workspace")
    expect(frameText).toContain("README.md exists.")
    expect(frameText).toContain("DIAGNOSTICS · 2 lines")
    expect(frameText).toContain("Reading additional input from stdin...")
    expect(frameText).toContain("Warning: diagnostics")
    expect(frameText).toContain("COMPLETED")
    expect(frameText).not.toContain("Workspace: /tmp/workspace README.md exists.")
  })

  test("labels renderer-bounded output tails without hiding control-plane truncation", async () => {
    const session = {
      id: "session-1",
      profileId: "profile-pi",
      repository: "/tmp/repository",
      promptDigest: "0".repeat(64),
      executionMode: "trusted_host" as const,
      isolationMode: "trusted_host" as const,
      state: "completed" as const,
      processId: null,
      evidenceDirectory: "/tmp/evidence",
    }
    const stdout = Array.from({ length: 60 }, (_, index) => `line-${index}`).join("\n")
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        sessions={{ status: "ready", sessions: [session] }}
        onSessionOutput={async () => ({
          status: "ready" as const,
          page: {
            sessionId: session.id,
            stdout,
            stderr: "",
            cursor: { stdout: stdout.length, stderr: 0 },
            complete: true,
            outputTruncated: true,
          },
        })}
      />,
      { width: 120, height: 32 },
    )

    await settle()
    const frameText = await frame()

    expect(frameText).toContain("RESULT · 60 lines · tail shown · supervisor truncated")
  })

  test("opens the profile view through the palette with discovery and authentication boundaries", async () => {
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{
          status: "ready",
          profiles: [{
            id: "profile-pi",
            name: "pi",
            executable: "/opt/bin/pi",
            readiness: "detected",
          }],
        }}
      />,
      { width: 120, height: 32 },
    )

    openPalette()
    await typeIntoPalette("profiles")
    press(KeyCodes.RETURN)
    await settle()
    const frameText = await frame()

    expect(frameText).toContain("Agent CLI profiles")
    expect(frameText).toContain("pi")
    expect(frameText).toContain("/opt/bin/pi")
    expect(frameText).toContain("Provider authentication: not verified")
  })

  test("filters the palette, runs entries, marks last-used, and closes on escape", async () => {
    const quits: string[] = []
    setup = await testRender(
      <App controlPlane={{ ...readyPlane, pendingApprovals: 1 }} onQuit={() => quits.push("quit")} />,
      { width: 120, height: 32 },
    )

    openPalette()
    let frameText = await frame()
    expect(frameText).toContain("Command palette")
    expect(frameText).toContain("[u]  session-launch")
    expect(frameText).toContain("type /trust")
    expect(frameText).toContain("(1/13)")

    await typeIntoPalette("approvals")
    frameText = await frame()
    expect(frameText).toContain("(1/1)")
    expect(frameText).toContain("approvals")
    expect(frameText).not.toContain("session-launch")

    press(KeyCodes.RETURN)
    await settle()
    frameText = await frame()
    expect(frameText).toContain("Approvals")

    openPalette()
    frameText = await frame()
    expect(frameText).toContain("[l]  approvals")

    press(KeyCodes.ESCAPE)
    await settle()
    expect(await frame()).not.toContain("Command palette")
  })

  test("palette profile-select cycles the launch target and reports single-profile unavailability", async () => {
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{
          status: "ready",
          profiles: [
            { id: "profile-pi", name: "pi", executable: "/opt/bin/pi", readiness: "connected" },
            { id: "profile-claude", name: "claude", executable: "/opt/bin/claude", readiness: "connected" },
          ],
        }}
      />,
      { width: 120, height: 32 },
    )

    const before = await frame()
    expect(before).toContain("› • pi")

    openPalette()
    await typeIntoPalette("profile-select")
    press(KeyCodes.RETURN)
    await settle()
    expect(await frame()).toContain("› • claude")
  })

  test("palette unavailable glyph carries a truthful reason", async () => {
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{
          status: "ready",
          profiles: [{
            id: "profile-pi",
            name: "pi",
            executable: "/opt/bin/pi",
            readiness: "connected",
          }],
        }}
      />,
      { width: 120, height: 32 },
    )

    openPalette()
    await typeIntoPalette("profile-select")
    const frameText = await frame()

    expect(frameText).toContain("[u]  profile-select")
    expect(frameText).toContain("only one ready profile")
  })

  test("keeps the session context focused on the selected launch target", async () => {
    setup = await testRender(
      <App
        controlPlane={readyPlane}
        profiles={{
          status: "ready",
          profiles: [
            { id: "profile-pi", name: "pi", executable: "/opt/bin/pi", readiness: "connected" },
            { id: "profile-claude", name: "claude", executable: "/opt/bin/claude", readiness: "connected" },
          ],
        }}
      />,
      { width: 120, height: 32 },
    )

    const frameText = await frame()
    expect(frameText).toContain("› • pi")
    expect(frameText).toContain("• claude")
    expect(frameText).not.toContain("› • claude")
  })

  test("clicking a palette entry runs it and closes the palette", async () => {
    setup = await testRender(<App controlPlane={readyPlane} />, { width: 120, height: 32 })

    openPalette()
    expect(await frame()).toContain("Command palette")

    await mouseAt("down", "[v]  overview")
    const frameText = await frame()
    expect(frameText).toContain("Capacity")
    expect(frameText).not.toContain("Command palette")
  })

  test("renders backend-owned capacity and approval counts on the Overview tab", async () => {
    setup = await testRender(
      <App
        controlPlane={{
          status: "ready",
          activeSessions: 2,
          maxSessions: 4,
          pendingApprovals: 1,
          hostBackend: {
            mode: "apple_virtualization",
            hostSystem: "Darwin",
            architecture: "arm64",
            ready: false,
            issues: ["Apple Virtualization.framework executor is not installed"],
          },
        }}
      />,
      { width: 120, height: 32 },
    )

    openPalette()
    await typeIntoPalette("overview")
    press(KeyCodes.RETURN)
    const frameText = await frame()

    expect(frameText).toContain("Odessus")
    expect(frameText).toContain("2 / 4")
    expect(frameText).toContain("1 pending")
    expect(frameText).toContain("apple_virtualization")
    expect(frameText).toContain("unavailable")
    expect(frameText).toContain("executor is")
  })
})