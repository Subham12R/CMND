import { createCliRenderer } from "@opentui/core"
import { createRoot } from "@opentui/react"
import "opentui-spinner/react"

import { App } from "./app"
import {
  AdapterClient,
  cancelSession,
  launchSession,
  loadControlPlaneState,
  loadProfilesState,
  loadSessionsState,
  loadStats,
  readSessionOutput,
  runProfileAction,
} from "./control-plane"

const renderer = await createCliRenderer({ exitOnCtrlC: true })
const root = createRoot(renderer)
const client = new AdapterClient()
const [controlPlane, profiles, sessions, stats] = await Promise.all([
  loadControlPlaneState(client),
  loadProfilesState(client),
  loadSessionsState(client),
  loadStats(client),
])

root.render(
  <App
    controlPlane={controlPlane}
    profiles={profiles}
    sessions={sessions}
    stats={stats}
    onProfileAction={(profileId, action) => runProfileAction(client, profileId, action)}
    onSessionLaunch={(request) => launchSession(client, request)}
    onSessionCancel={(sessionId, reason) => cancelSession(client, sessionId, reason)}
    onSessionsRefresh={() => loadSessionsState(client)}
    onSessionOutput={(sessionId, cursor) => readSessionOutput(client, sessionId, cursor)}
    onQuit={() => process.exit(0)}
  />,
)

renderer.on("destroy", () => {
  void client.close()
})

process.once("exit", () => {
  void client.close()
})
