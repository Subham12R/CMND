import { createCliRenderer } from "@opentui/core"
import { createRoot } from "@opentui/react"
import "opentui-spinner/react"

import { App } from "./app"
import {
  AdapterClient,
  cancelSession,
  decideApproval,
  launchSession,
  loadApprovalsState,
  loadControlPlaneState,
  loadExtensionsState,
  loadProfilesState,
  loadRouterModelsState,
  loadSessionsState,
  loadStats,
  readSessionOutput,
  registerCustomProfile,
  routeTask,
  registerExtension,
  runProfileAction,
} from "./control-plane"

const renderer = await createCliRenderer({ exitOnCtrlC: true })
const root = createRoot(renderer)
const client = new AdapterClient()
const onProfileAction = (profileId: string, action: Parameters<typeof runProfileAction>[2]) =>
  runProfileAction(client, profileId, action)
const onRoute = (repository: string, prompt: string, model?: string) =>
  routeTask(client, repository, prompt, model)
const onCustomProfile = (path: string, launchArgs: string[]) =>
  registerCustomProfile(client, path, launchArgs)
const onApprovalDecision = (
  requestId: string,
  decision: Parameters<typeof decideApproval>[2],
  reason: string,
) => decideApproval(client, requestId, decision, reason)
const onExtensionRegister = (manifestPath: string) => registerExtension(client, manifestPath)
const onSessionLaunch = (request: Parameters<typeof launchSession>[1]) => launchSession(client, request)
const onSessionCancel = (sessionId: string, reason: string) => cancelSession(client, sessionId, reason)
const onApprovalsRefresh = () => loadApprovalsState(client)
const onExtensionsRefresh = () => loadExtensionsState(client)
const onSessionsRefresh = () => loadSessionsState(client)
const onSessionOutput = (sessionId: string, cursor: Parameters<typeof readSessionOutput>[2]) =>
  readSessionOutput(client, sessionId, cursor)
const [controlPlane, profiles, routerModels, approvals, extensions, sessions, stats] = await Promise.all([
  loadControlPlaneState(client),
  loadProfilesState(client),
  loadRouterModelsState(client),
  loadApprovalsState(client),
  loadExtensionsState(client),
  loadSessionsState(client),
  loadStats(client),
])

root.render(
  <App
    controlPlane={controlPlane}
    profiles={profiles}
    routerModels={routerModels}
    approvals={approvals}
    extensions={extensions}
    sessions={sessions}
    stats={stats}
    onProfileAction={onProfileAction}
    onRoute={onRoute}
    onCustomProfile={onCustomProfile}
    onApprovalDecision={onApprovalDecision}
    onExtensionRegister={onExtensionRegister}
    onSessionLaunch={onSessionLaunch}
    onSessionCancel={onSessionCancel}
    onApprovalsRefresh={onApprovalsRefresh}
    onExtensionsRefresh={onExtensionsRefresh}
    onSessionsRefresh={onSessionsRefresh}
    onSessionOutput={onSessionOutput}
    onQuit={() => process.exit(0)}
  />,
)

renderer.on("destroy", () => {
  void client.close()
})

process.once("exit", () => {
  void client.close()
})
