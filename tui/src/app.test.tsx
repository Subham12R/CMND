import { afterEach, describe, expect, test } from "bun:test"
import { KeyCodes, type TestRendererSetup } from "@opentui/core/testing"
import { testRender } from "@opentui/react/test-utils"
import "opentui-spinner/react"
import { act } from "react"

import { App } from "./app"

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
  test("renders the mockup three-panel shell", async () => {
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

    const panelHeader = frameText.split("\n").find((line) => line.includes("Odessus")) ?? ""
    expect(panelHeader).toContain("Odessus")
    expect(panelHeader).toContain("Session")
    expect(panelHeader).toContain("Overview")
    expect(frameText).not.toContain("Extensions: 2 · Approvals: 1 pending")
    expect(frameText).not.toContain("/tmp/repository")
    expect(frameText).not.toContain("No session selected")
    expect(frameText).not.toContain("Trusted-host acknowledgement")
    expect(frameText).toContain("Agents")
    expect(frameText).toContain("●")
    expect(frameText).toContain("○")
    expect(frameText).toContain("2 Active Agents")
    expect(frameText).toContain("Out — · In —")
    expect(frameText).toContain("Describe what you wanna build!")
  })

  test("F-keys switch the center panel view", async () => {
    setup = await testRender(<App controlPlane={readyPlane} />, { width: 120, height: 32 })
    await frame()

    for (const [key, expected] of [
      [KeyCodes.F2, "Capacity"],
      [KeyCodes.F3, "Approvals"],
      [KeyCodes.F4, "Extensions"],
      [KeyCodes.F5, "Session listing unavailable"],
    ] as const) {
      press(key)
      expect(await frame()).toContain(expected)
    }
    press(KeyCodes.F1)
    expect(await frame()).toContain("Describe what you wanna build!")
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

    press(KeyCodes.F2)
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

  test("requires acknowledgement for launch and wires cancellation", async () => {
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
    expect(await frame()).toContain("acknowledgement required")

    press(KeyCodes.F6)
    await settle()
    expect(await frame()).toContain("Trusted-host acknowledgement: YES")

    press(KeyCodes.RETURN)
    await settle()
    expect(launches).toEqual(["profile-pi:run fixture:true"])
    expect(await frame()).toContain("Session running")

    press(KeyCodes.F7)
    await settle()
    expect(cancellations).toEqual(["session-1"])
    expect(await frame()).toContain("Session cancelled")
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
              stdout: "fixture live output\\n",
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

    press(KeyCodes.F5)
    const immediateFrame = await frame()
    await settle()
    const frameText = await frame()

    expect(immediateFrame).toContain("Managed sessions")

    expect(outputCalls[0]).toBe("session-1:0:0")
    expect(frameText).toContain("Managed sessions")
    expect(frameText).toContain("Selected running")
    expect(frameText).toContain("trusted_host")
    expect(frameText).toContain("Output tail")
    expect(frameText).toContain("fixture live output")
    expect(frameText).toContain("/tmp/evidence")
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
            stdout: "home live output\\n",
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

    expect(frameText).toContain("Session running")
    expect(frameText).toContain("home live output")
    expect(frameText).toContain("trusted_host")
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
    expect(frameText).toContain("acknowledgement required")
    expect(frameText).toContain("(1/9)")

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
    expect(before).toContain("› ● pi")

    openPalette()
    await typeIntoPalette("profile-select")
    press(KeyCodes.RETURN)
    await settle()
    expect(await frame()).toContain("› ● claude")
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

  test("hover highlights and click selects the launch target in the Agents sidebar", async () => {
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

    let frameText = await frame()
    expect(frameText).toContain("› ● pi")
    expect(frameText).not.toContain("› ● claude")

    await mouseAt("move", "● claude")
    expect(await frame()).toContain("› ● claude")

    await mouseAt("down", "● claude")
    await mouseAt("move", "└─")
    frameText = await frame()
    expect(frameText).toContain("› ● claude")
    expect(frameText).toContain("  ● pi")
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

    press(KeyCodes.F2)
    const frameText = await frame()

    expect(frameText).toContain("Odessus")
    expect(frameText).toContain("2 / 4")
    expect(frameText).toContain("1 pending")
    expect(frameText).toContain("apple_virtualization")
    expect(frameText).toContain("unavailable")
    expect(frameText).toContain("executor is")
  })
})