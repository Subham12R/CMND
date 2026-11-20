import { useKeyboard } from "@opentui/react"
import { useEffect, useRef, useState, type ReactNode } from "react"

import {
  type ApprovalsState,
  type ExtensionsState,
  type HostBackendReadiness,
  type ManagedSession,
  type OperatorActionResult,
  type ProfileAction,
  type ProfileActionResult,
  type ProfilesState,
  type RouterDecision,
  type RouterModelsState,
  type RouterState,
  type SessionLaunchRequest,
  type SessionMutationResult,
  type SessionOutputCursor,
  type SessionOutputState,
  type SessionsState,
  type StatsState,
} from "./control-plane"

export type ControlPlaneState =
  | { status: "connecting" }
  | { status: "unavailable"; reason: string }
  | {
      status: "ready"
      activeSessions: number
      maxSessions: number
      pendingApprovals: number
      extensions?: number
      hostBackend?: HostBackendReadiness
    }

export interface AppProps {
  controlPlane: ControlPlaneState
  profiles?: ProfilesState
  routerModels?: RouterModelsState
  approvals?: ApprovalsState
  extensions?: ExtensionsState
  sessions?: SessionsState
  stats?: StatsState
  repository?: string
  onProfileAction?: (
    profileId: string,
    action: ProfileAction,
  ) => Promise<ProfileActionResult>
  onRoute?: (repository: string, prompt: string, model?: string) => Promise<RouterState>
  onCustomProfile?: (
    path: string,
    launchArgs: string[],
  ) => Promise<ProfileActionResult>
  onApprovalDecision?: (
    requestId: string,
    decision: "approve" | "deny",
    reason: string,
  ) => Promise<OperatorActionResult>
  onExtensionRegister?: (manifestPath: string) => Promise<OperatorActionResult>
  onSessionLaunch?: (
    request: SessionLaunchRequest,
  ) => Promise<SessionMutationResult>
  onSessionCancel?: (
    sessionId: string,
    reason: string,
  ) => Promise<SessionMutationResult>
  onApprovalsRefresh?: () => Promise<ApprovalsState>
  onExtensionsRefresh?: () => Promise<ExtensionsState>
  onSessionsRefresh?: () => Promise<SessionsState>
  onSessionOutput?: (
    sessionId: string,
    cursor: SessionOutputCursor,
  ) => Promise<SessionOutputState>
  onQuit?: () => void
}

type ViewName =
  | "Session"
  | "Overview"
  | "Approvals"
  | "Extensions"
  | "Sessions"
  | "Profiles"

type RouterDisplayState = RouterState | { status: "idle" | "routing" }

type PaletteAction =
  | "session-launch"
  | "profiles"
  | "sessions"
  | "overview"
  | "session"
  | "approvals"
  | "extensions"
  | "profile-select"
  | "trust"
  | "cancel"
  | "auto-route"
  | "router-model"
  | "quit"

interface PaletteEntry {
  action: PaletteAction
  label: string
  subtitle: string
  available: boolean
  reason?: string
}

const COLORS = {
  canvas: "#1c1c1c",
  border: "#00c8e8",
  active: "#00d9ff",
  primary: "#e5e7eb",
  secondary: "#a1a1aa",
  muted: "#71717a",
  faint: "#52525b",
  input: "#5678b2",
  success: "#4ade80",
  warning: "#eab308",
  danger: "#f87171",
} as const

const PALETTE_VIEWS: Record<string, ViewName> = {
  session: "Session",
  overview: "Overview",
  approvals: "Approvals",
  extensions: "Extensions",
  sessions: "Sessions",
  profiles: "Profiles",
}

function statusSummary(state: ControlPlaneState): { label: string; color: string } {
  switch (state.status) {
    case "connecting":
      return { label: "CONNECTING", color: COLORS.warning }
    case "unavailable":
      return { label: "UNAVAILABLE", color: COLORS.danger }
    case "ready":
      return { label: "LOCAL / READY", color: COLORS.success }
  }
}

function LoadingRow({ label, color }: { label: string; color: string }) {
  return (
    <box flexDirection="row" gap={1}>
      <spinner name="dots" color={color} />
      <text fg={color}>{label}</text>
    </box>
  )
}

function isActiveSession(session: ManagedSession): boolean {
  return (
    session.state === "queued" ||
    session.state === "running" ||
    session.state === "approval_pending"
  )
}

function activeSessionCount(
  state: ControlPlaneState,
  sessions: SessionsState,
): number {
  if (sessions.status === "ready") {
    return sessions.sessions.filter(isActiveSession).length
  }
  return state.status === "ready" ? state.activeSessions : 0
}

function isReadyProfile(readiness: string): boolean {
  return readiness !== "unavailable"
}

function OverviewPanel({
  state,
  sessions,
}: {
  state: ControlPlaneState
  sessions: SessionsState
}) {
  if (state.status === "unavailable") {
    return (
      <box flexDirection="column" gap={1}>
        <text fg={COLORS.danger}>Control plane unavailable</text>
        <text fg={COLORS.secondary} wrapMode="word">{state.reason}</text>
        <text fg={COLORS.muted} wrapMode="word">Odessus is fail-closed until the local control plane is ready.</text>
      </box>
    )
  }

  if (state.status === "connecting") {
    return (
      <box flexDirection="column" gap={1}>
        <LoadingRow label="Connecting…" color={COLORS.warning} />
        <text fg={COLORS.muted}>Local stdio only</text>
      </box>
    )
  }

  return (
    <box flexDirection="column" gap={1}>
      <text fg={COLORS.primary}>Agents</text>
      <text fg={COLORS.secondary}>{activeSessionCount(state, sessions)} active</text>
      <text fg={COLORS.primary}>Approvals</text>
      <text fg={COLORS.secondary}>{state.pendingApprovals} pending</text>
      <text fg={COLORS.primary}>Capacity</text>
      <text fg={COLORS.secondary}>{activeSessionCount(state, sessions)} / {state.maxSessions}</text>
      {state.hostBackend !== undefined && (
        <>
          <text fg={COLORS.primary}>Backend</text>
          <text
            fg={state.hostBackend.ready === true ? COLORS.success : state.hostBackend.ready === false ? COLORS.warning : COLORS.muted}
          >
            {state.hostBackend.mode ?? "none"} · {state.hostBackend.ready === true ? "ready" : state.hostBackend.ready === false ? "unavailable" : "unsupported"}
          </text>
          {state.hostBackend.issues[0] !== undefined && (
            <text fg={COLORS.muted} wrapMode="word">{state.hostBackend.issues[0]}</text>
          )}
        </>
      )}
      <box flexGrow={1} />
      <text fg={COLORS.success}>{statusSummary(state).label}</text>
    </box>
  )
}

function sessionColor(state: string): string {
  switch (state) {
    case "running":
      return COLORS.success
    case "approval_pending":
      return COLORS.warning
    case "failed":
      return COLORS.danger
    default:
      return COLORS.secondary
  }
}

const OUTPUT_TAIL_LINES = 48
const OUTPUT_TAIL_CHARS = 3_000

type FormattedOutput = {
  lines: string[]
  lineCount: number
  tailShown: boolean
}

type ChatTurn = {
  id: string
  prompt: string
  status: "awaiting_trust" | "routing" | "launching" | "running" | "completed" | "failed"
  sessionId?: string
  profileName?: string
  routerModel?: string
  message?: string
}

function formatOutput(value: string): FormattedOutput {
  const lines = value.replace(/\r\n?/g, "\n").split("\n")
  while (lines.at(-1) === "") {
    lines.pop()
  }

  const lineCount = lines.length
  let tailLines = lines.slice(-OUTPUT_TAIL_LINES)
  let tailShown = tailLines.length < lineCount
  if (tailLines.join("\n").length > OUTPUT_TAIL_CHARS) {
    const text = `…${tailLines.join("\n").slice(-(OUTPUT_TAIL_CHARS - 1))}`
    tailLines = text.split("\n")
    tailShown = true
  }

  return { lines: tailLines, lineCount, tailShown }
}

function OutputLines({
  lines,
  color,
  empty,
}: {
  lines: string[]
  color: string
  empty?: string
}) {
  if (lines.length === 0) {
    return empty === undefined ? null : <text fg={color}>{empty}</text>
  }
  return (
    <box flexDirection="column">
      {lines.map((line, index) => (
        <text key={`${index}-${line}`} fg={color} wrapMode="word">{line || " "}</text>
      ))}
    </box>
  )
}

function SessionOutput({
  state,
  sessionId,
}: {
  state: SessionOutputState
  sessionId: string
}) {
  if (state.status === "loading") {
    return <LoadingRow label="Reading bounded output…" color={COLORS.muted} />
  }
  if (state.status !== "ready") {
    return <text fg={COLORS.warning} wrapMode="word">Output unavailable: {state.reason}</text>
  }
  if (state.page.sessionId !== sessionId) {
    return <text fg={COLORS.warning}>Output belongs to another session; waiting for refresh.</text>
  }
  const stdout = formatOutput(state.page.stdout)
  const stderr = formatOutput(state.page.stderr)
  const stdoutLabel = stdout.lineCount === 1 ? "line" : "lines"
  const stderrLabel = stderr.lineCount === 1 ? "line" : "lines"
  return (
    <box flexDirection="column" gap={1}>
      <box flexDirection="column">
        <text fg={state.page.outputTruncated ? COLORS.warning : COLORS.active}>
          {`RESULT · ${stdout.lineCount} ${stdoutLabel}${stdout.tailShown ? " · tail shown" : ""}${state.page.outputTruncated ? " · supervisor truncated" : ""}`}
        </text>
        <OutputLines lines={stdout.lines} color={COLORS.primary} empty="No stdout yet." />
      </box>
      {stderr.lines.length > 0 && (
        <box flexDirection="column" border borderColor={COLORS.faint} paddingX={1}>
          <text fg={COLORS.warning}>
            {`DIAGNOSTICS · ${stderr.lineCount} ${stderrLabel}${stderr.tailShown ? " · tail shown" : ""}`}
          </text>
          <OutputLines lines={stderr.lines} color={COLORS.muted} />
        </box>
      )}
      <text fg={state.page.complete ? COLORS.success : COLORS.warning}>
        {state.page.complete ? "COMPLETED" : "LIVE · refreshing locally"}
      </text>
    </box>
  )
}

function RouterStatus({ router }: { router: RouterDisplayState }) {
  if (router.status === "idle") {
    return null
  }
  if (router.status === "routing") {
    return <LoadingRow label="Routing with LM Studio…" color={COLORS.warning} />
  }
  if (router.status === "blocked" || router.status === "unavailable") {
    return <text fg={COLORS.warning} wrapMode="word">Router unavailable: {router.reason}</text>
  }
  if (router.status !== "ready") {
    return null
  }
  return (
    <box width="100%" height={4} border borderColor={COLORS.faint} paddingX={1}>
      <text fg={COLORS.secondary} wrapMode="word">
        {`Router suggests ${router.profile.name}\n${router.decision.rationale}\nconfidence ${Math.round(router.decision.confidence * 100)}% · advisory: policy decides where it runs`}
      </text>
    </box>
  )
}

function SessionTranscript({
  state,
  sessions,
  selectedSessionIndex,
  output,
  action,
  message,
  router,
  turns,
  activeTurnId,
}: {
  state: ControlPlaneState
  sessions: SessionsState
  selectedSessionIndex: number
  output: SessionOutputState
  action: "route" | "launch" | "cancel" | null
  message: string | null
  router: RouterDisplayState
  turns: ChatTurn[]
  activeTurnId: string | null
}) {
  const selected = sessions.status === "ready"
    ? sessions.sessions[selectedSessionIndex] ?? sessions.sessions[0]
    : undefined
  const hasTranscript = turns.length > 0 || selected !== undefined

  if (state.status === "unavailable") {
    return (
      <box flexGrow={1} flexDirection="column" justifyContent="center" gap={1}>
        <text fg={COLORS.danger}>Session controls unavailable</text>
        <text fg={COLORS.secondary} wrapMode="word">{state.reason}</text>
        <text fg={COLORS.muted} wrapMode="word">Odessus is fail-closed until the local control plane is ready.</text>
      </box>
    )
  }

  if (state.status === "connecting") {
    return (
      <box flexGrow={1} flexDirection="column" justifyContent="center" gap={1}>
        <LoadingRow label="Preparing local session plane…" color={COLORS.warning} />
        <text fg={COLORS.muted}>Local stdio only</text>
      </box>
    )
  }

  if (!hasTranscript) {
    return (
      <box flexGrow={1} flexDirection="column" justifyContent="center" gap={1}>
        <text fg={COLORS.active}>Odessus</text>
        <text fg={COLORS.primary}>Ask what to build, fix, or check.</text>
        <text fg={COLORS.muted}>Each message becomes a supervised local turn.</text>
      </box>
    )
  }

  return (
    <scrollbox flexGrow={1} width="100%" paddingRight={1}>
      <box flexDirection="column" gap={1}>
        {turns.map((turn) => (
          <box key={turn.id} flexDirection="column" gap={1}>
            <box border borderColor={COLORS.faint} paddingX={1}>
              <text fg={COLORS.primary} wrapMode="word">{turn.prompt}</text>
            </box>
            {turn.status === "awaiting_trust" && (
              <text fg={COLORS.warning} wrapMode="word">
                Trusted-host access is required. Type /trust to acknowledge, then this turn will launch.
              </text>
            )}
            {turn.status === "routing" && router.status !== "routing" && (
              <LoadingRow label="Routing with LM Studio…" color={COLORS.warning} />
            )}
            {turn.status === "launching" && <LoadingRow label="Launching supervised turn…" color={COLORS.warning} />}
            {turn.profileName !== undefined && (
              <text fg={COLORS.muted} wrapMode="word">
                {turn.routerModel === undefined
                  ? `Harness · ${turn.profileName} · Router bypassed · CLI model not reported`
                  : `Harness · ${turn.profileName} · Router model · ${turn.routerModel} · CLI model not reported`}
              </text>
            )}
            {turn.id === activeTurnId && <RouterStatus router={router} />}
            {turn.id === activeTurnId && selected !== undefined && turn.sessionId === selected.id && (
              <box flexDirection="column" paddingX={1}>
                <text fg={sessionColor(selected.state)}>
                  {turn.profileName ?? selected.profileId} · {selected.state} · {selected.isolationMode}
                </text>
                <SessionOutput state={output} sessionId={selected.id} />
              </box>
            )}
            {turn.status === "failed" && turn.message !== undefined && (
              <text fg={COLORS.danger} wrapMode="word">{turn.message}</text>
            )}
          </box>
        ))}
        {turns.length === 0 && selected !== undefined && (
          <box flexDirection="column" gap={1}>
            <text fg={sessionColor(selected.state)}>
              Managed session · {selected.profileId} · {selected.state} · {selected.isolationMode}
            </text>
            <SessionOutput state={output} sessionId={selected.id} />
          </box>
        )}
        {message !== null && !turns.some((turn) => (
          turn.id === activeTurnId && turn.status === "failed" && turn.message === message
        )) && <text fg={COLORS.secondary} wrapMode="word">{message}</text>}
        {action === "cancel" && <LoadingRow label="Cancelling supervised turn…" color={COLORS.warning} />}
      </box>
    </scrollbox>
  )
}

function HoverRow({
  active,
  onSelect,
  height,
  children,
}: {
  active: boolean
  onSelect: () => void
  height?: number
  children: ReactNode
}) {
  const [hovered, setHovered] = useState(false)
  return (
    <box
      height={height}
      flexDirection="row"
      alignItems="center"
      backgroundColor={hovered ? "#26262b" : undefined}
      onMouseOver={() => setHovered(true)}
      onMouseOut={() => setHovered(false)}
      onMouseDown={() => {
        setHovered(true)
        onSelect()
      }}
    >
      <text width={2} fg={active ? COLORS.active : hovered ? COLORS.primary : COLORS.faint}>
        {active || hovered ? "›" : " "}
      </text>
      {children}
    </box>
  )
}

function SessionList({
  sessions,
  selectedIndex,
  onSelect,
}: {
  sessions: ManagedSession[]
  selectedIndex: number
  onSelect: (index: number) => void
}) {
  return (
    <box flexDirection="column" gap={1}>
      {sessions.slice(0, 8).map((session, index) => (
        <HoverRow key={session.id} active={index === selectedIndex} onSelect={() => onSelect(index)}>
          <text width={9} fg={COLORS.primary}>{session.id.slice(0, 9)}</text>
          <text fg={sessionColor(session.state)}>{session.state}</text>
        </HoverRow>
      ))}
      {sessions.length > 8 && <text fg={COLORS.faint}>+ {sessions.length - 8} more sessions</text>}
    </box>
  )
}

function SessionsPanel({
  state,
  selectedIndex,
  output,
  action,
  message,
  onSelectSession,
}: {
  state: SessionsState
  selectedIndex: number
  output: SessionOutputState
  action: "route" | "launch" | "cancel" | null
  message: string | null
  onSelectSession: (index: number) => void
}) {
  if (state.status === "unavailable") {
    return (
      <box flexDirection="column" gap={1}>
        <text fg={COLORS.danger}>Session listing unavailable</text>
        <text fg={COLORS.secondary} wrapMode="word">{state.reason}</text>
        <text fg={COLORS.muted}>The operator plane will not guess at session state.</text>
      </box>
    )
  }
  if (state.sessions.length === 0) {
    return (
      <box flexDirection="column" gap={1}>
        <text fg={COLORS.primary}>No managed sessions</text>
        <text fg={COLORS.muted}>Return to Session with /session to launch a trusted-host turn.</text>
      </box>
    )
  }

  const selected = state.sessions[selectedIndex] ?? state.sessions[0]
  return (
    <box flexDirection="column" gap={1}>
      <text fg={COLORS.primary}>Managed sessions</text>
      <SessionList sessions={state.sessions} selectedIndex={selectedIndex} onSelect={onSelectSession} />
      <text fg={sessionColor(selected.state)}>Selected {selected.state}</text>
      <text fg={COLORS.secondary}>id: {selected.id}</text>
      <text fg={COLORS.secondary}>profile: {selected.profileId}</text>
      <text fg={COLORS.secondary} wrapMode="word">repository: {selected.repository}</text>
      <text fg={COLORS.warning}>isolation: {selected.isolationMode} · not isolated</text>
      <text fg={COLORS.muted}>pid: {selected.processId ?? "—"}</text>
      <text fg={COLORS.muted} wrapMode="word">evidence: {selected.evidenceDirectory}</text>
      <text fg={COLORS.primary}>Output tail</text>
      <SessionOutput state={output} sessionId={selected.id} />
      {action !== null && (
        <LoadingRow
          label={
            action === "route"
              ? "Routing with LM Studio…"
              : action === "cancel"
                ? "Cancelling…"
                : "Launching…"
          }
          color={COLORS.warning}
        />
      )}
      {message !== null && <text fg={COLORS.primary} wrapMode="word">{message}</text>}
      <text fg={COLORS.muted}>↑/↓ select · /cancel to stop the active turn</text>
    </box>
  )
}

function readinessColor(readiness: string): string {
  switch (readiness) {
    case "connected":
      return COLORS.success
    case "executable_ready":
      return "#60a5fa"
    case "unavailable":
      return COLORS.danger
    default:
      return COLORS.secondary
  }
}

type CustomProfileDraft = {
  stage: "path" | "args"
  path: string
  value: string
}

function Profiles({
  state,
  selectedIndex,
  action,
  message,
  customProfile,
  onCustomProfileInput,
  onCustomProfileSubmit,
  onCustomProfileCancel,
}: {
  state: ProfilesState
  selectedIndex: number
  action: ProfileAction | "custom" | null
  message: string | null
  customProfile: CustomProfileDraft | null
  onCustomProfileInput: (value: string) => void
  onCustomProfileSubmit: (value: string) => void
  onCustomProfileCancel: () => void
}) {
  if (state.status === "unavailable") {
    return (
      <box flexDirection="column" gap={1}>
        <text fg={COLORS.danger}>Profile discovery unavailable</text>
        <text fg={COLORS.secondary} wrapMode="word">{state.reason}</text>
      </box>
    )
  }

  const selected = state.profiles[selectedIndex]
  return (
    <box flexDirection="column" gap={1}>
      <text fg={COLORS.primary}>Agent CLI profiles</text>
      {state.profiles.length === 0 && (
        <>
          <text fg={COLORS.primary}>No known agent CLIs found</text>
          <text fg={COLORS.muted}>Discovery checks only the configured local CLI names.</text>
        </>
      )}
      {state.profiles.map((profile, index) => (
        <box key={profile.id} flexDirection="column">
          <box flexDirection="row">
            <text width={2} fg={index === selectedIndex ? COLORS.active : COLORS.faint}>
              {index === selectedIndex ? "›" : " "}
            </text>
            <text width={12} fg={COLORS.primary}>{profile.name}</text>
            <text fg={readinessColor(profile.readiness)}>{profile.readiness}</text>
          </box>
          <text fg={COLORS.secondary}>  {profile.executable}</text>
        </box>
      ))}
      {action !== null && (
        <LoadingRow
          label={
            action === "probe"
              ? "Probing executable…"
              : action === "connect"
                ? "Saving connected profile…"
                : "Registering custom profile…"
          }
          color={COLORS.warning}
        />
      )}
      {customProfile !== null && (
        <box flexDirection="column" border borderColor={COLORS.input} paddingX={1}>
          <text fg={COLORS.active}>
            {customProfile.stage === "path" ? "Custom executable path" : "Launch argv template"}
          </text>
          <input
            key={customProfile.stage}
            width="100%"
            placeholder={customProfile.stage === "path" ? "/absolute/path/to/agent" : "--print {prompt}"}
            value={customProfile.value}
            onInput={onCustomProfileInput}
            onSubmit={onCustomProfileSubmit as never}
            onKeyDown={(event) => {
              if (event.name === "escape") {
                onCustomProfileCancel()
              }
            }}
            focused
          />
          <text fg={COLORS.faint}>Enter submit · Esc cancel</text>
        </box>
      )}
      {message !== null && <text fg={COLORS.primary} wrapMode="word">{message}</text>}
      <text fg={COLORS.muted}>↑/↓ select · p probe · c connect · r custom executable</text>
      <text fg={COLORS.muted}>Provider authentication: not verified</text>
      {selected !== undefined && selected.readiness === "detected" && (
        <text fg={COLORS.muted}>Probe this executable before connecting it.</text>
      )}
      {selected !== undefined && selected.readiness === "connected" && (
        <text fg={COLORS.success}>Connected locally; provider authentication remains unverified.</text>
      )}
    </box>
  )
}

function approvalColor(status: string): string {
  switch (status) {
    case "pending":
      return COLORS.warning
    case "approved":
      return COLORS.success
    case "denied":
    case "expired":
      return COLORS.danger
    default:
      return COLORS.secondary
  }
}

function ApprovalsPanel({
  state,
  selectedIndex,
  action,
  message,
  onSelect,
}: {
  state: ApprovalsState
  selectedIndex: number
  action: "approve" | "deny" | null
  message: string | null
  onSelect: (index: number) => void
}) {
  if (state.status === "unavailable") {
    return (
      <box flexDirection="column" gap={1}>
        <text fg={COLORS.danger}>Approval queue unavailable</text>
        <text fg={COLORS.secondary} wrapMode="word">{state.reason}</text>
        <text fg={COLORS.muted}>Odessus will not guess at capability scope or approval state.</text>
      </box>
    )
  }
  if (state.approvals.length === 0) {
    return (
      <box flexDirection="column" gap={1}>
        <text fg={COLORS.primary}>No pending approvals</text>
        <text fg={COLORS.muted}>Requests are session-scoped and expire after five minutes.</text>
      </box>
    )
  }

  const selected = state.approvals[selectedIndex] ?? state.approvals[0]
  return (
    <box flexDirection="column" gap={1}>
      <text fg={COLORS.primary}>Pending capability approvals</text>
      {state.approvals.map((approval, index) => (
        <HoverRow
          key={approval.id}
          active={index === selectedIndex}
          onSelect={() => onSelect(index)}
        >
          <text width={12} fg={COLORS.primary}>{approval.requestingAgent}</text>
          <text width={18} fg={approvalColor(approval.status)}>{approval.capability}</text>
          <text fg={COLORS.muted}>{approval.id.slice(0, 8)}</text>
        </HoverRow>
      ))}
      <text fg={approvalColor(selected.status)}>
        Selected {selected.status} · {selected.requestingAgent} · {selected.capability}
      </text>
      <text fg={COLORS.secondary} wrapMode="word">why: {selected.justification}</text>
      <text fg={COLORS.secondary} wrapMode="word">scope: {JSON.stringify(selected.scope)}</text>
      <text fg={COLORS.muted} wrapMode="word">expires: {selected.expiresAt}</text>
      {action !== null && <LoadingRow label={action === "approve" ? "Granting one-use approval…" : "Recording denial…"} color={COLORS.warning} />}
      {message !== null && <text fg={COLORS.primary} wrapMode="word">{message}</text>}
      <text fg={COLORS.muted}>↑/↓ select · a approve · d deny</text>
    </box>
  )
}

function ExtensionsPanel({
  state,
  selectedIndex,
  action,
  message,
  manifestPath,
  onSelect,
  onManifestPathInput,
  onManifestPathSubmit,
  onManifestPathCancel,
}: {
  state: ExtensionsState
  selectedIndex: number
  action: "register" | null
  message: string | null
  manifestPath: string | null
  onSelect: (index: number) => void
  onManifestPathInput: (value: string) => void
  onManifestPathSubmit: (value: string) => void
  onManifestPathCancel: () => void
}) {
  if (state.status === "unavailable") {
    return (
      <box flexDirection="column" gap={1}>
        <text fg={COLORS.danger}>Extension registry unavailable</text>
        <text fg={COLORS.secondary} wrapMode="word">{state.reason}</text>
        <text fg={COLORS.muted}>Only explicit local manifests can be registered.</text>
      </box>
    )
  }
  const selected = state.extensions[selectedIndex] ?? state.extensions[0]
  return (
    <box flexDirection="column" gap={1}>
      <text fg={COLORS.primary}>Local extension registry</text>
      {state.extensions.length === 0 && (
        <text fg={COLORS.muted}>No local skill or MCP manifests are registered.</text>
      )}
      {state.extensions.map((extension, index) => (
        <HoverRow
          key={extension.id}
          active={index === selectedIndex}
          onSelect={() => onSelect(index)}
        >
          <text width={18} fg={COLORS.primary}>{extension.name}</text>
          <text width={8} fg={COLORS.secondary}>{extension.kind}</text>
          <text fg={approvalColor(extension.status)}>{extension.status}</text>
        </HoverRow>
      ))}
      {selected !== undefined && (
        <>
          <text fg={COLORS.secondary}>version: {selected.version}</text>
          <text fg={COLORS.secondary} wrapMode="word">source: {selected.sourcePath}</text>
          <text fg={COLORS.muted}>profiles: {selected.compatibleProfileKinds.join(", ")}</text>
          <text fg={COLORS.faint}>sha256: {selected.contentDigest}</text>
        </>
      )}
      {action !== null && <LoadingRow label="Registering extension manifest…" color={COLORS.warning} />}
      {manifestPath !== null && (
        <box flexDirection="column" border borderColor={COLORS.input} paddingX={1}>
          <text fg={COLORS.active}>Manifest path</text>
          <input
            width="100%"
            placeholder="/absolute/path/to/manifest.json"
            value={manifestPath}
            onInput={onManifestPathInput}
            onSubmit={onManifestPathSubmit as never}
            onKeyDown={(event) => {
              if (event.name === "escape") {
                onManifestPathCancel()
              }
            }}
            focused
          />
          <text fg={COLORS.faint}>Enter submit · Esc cancel</text>
        </box>
      )}
      {message !== null && <text fg={COLORS.primary} wrapMode="word">{message}</text>}
      <text fg={COLORS.muted}>↑/↓ select · r register manifest</text>
      <text fg={COLORS.muted}>Registration only; application remains adapter-gated.</text>
    </box>
  )
}

function formatTokenCount(value: number | null): string {
  if (value === null) {
    return "—"
  }
  return value >= 1_000 ? `${Math.round(value / 1_000)}K` : String(value)
}

function StatsBar({ stats }: { stats: StatsState }) {
  if (stats.status !== "ready") {
    return (
      <text fg={COLORS.faint}>stats unavailable · {stats.reason}</text>
    )
  }
  const sessionCounts = Object.entries(stats.stats.sessions)
    .map(([state, count]) => `${count} ${state}`)
    .join(" · ")
  const mcp = Object.entries(stats.stats.mcpServers)
    .map(([name, count]) => `${name} ${count}`)
    .join(" · ")
  const backend = stats.stats.hostBackend
  const backendLabel = `${backend.mode ?? "none"} · ${backend.ready === true ? "ready" : backend.ready === false ? "unavailable" : "unsupported"}`
  return (
    <box flexDirection="column" gap={0}>
      <text fg={COLORS.muted}>
        Active {stats.stats.activeSessions}/{stats.stats.maxSessions} · Approvals {stats.stats.pendingApprovals} · Extensions {stats.stats.extensions ?? "—"} · Backend {backendLabel}
      </text>
      <text fg={COLORS.muted}>
        MCP (configured) {mcp || "—"} · {sessionCounts || "no sessions"} · Out {formatTokenCount(stats.stats.tokens.out)} · In {formatTokenCount(stats.stats.tokens.in)}
      </text>
    </box>
  )
}

function repositoryLabel(repository: string): string {
  const normalized = repository.replace(/[\\/]+$/, "")
  return normalized.split(/[\\/]/).at(-1) || normalized
}

function SessionContext({
  controlPlane,
  profiles,
  approvals,
  extensions,
  sessions,
  stats,
  repository,
  router,
  routerModels,
  selectedRouterModel,
  trustedHostAcknowledged,
  selectedSessionIndex,
  selectedProfileIndex,
  manualProfileId,
}: {
  controlPlane: ControlPlaneState
  profiles: ProfilesState
  approvals: ApprovalsState
  extensions: ExtensionsState
  sessions: SessionsState
  stats: StatsState
  repository: string
  router: RouterDisplayState
  routerModels: RouterModelsState
  selectedRouterModel: string | null
  trustedHostAcknowledged: boolean
  selectedSessionIndex: number
  selectedProfileIndex: number
  manualProfileId: string | null
}) {
  const selected = sessions.status === "ready"
    ? sessions.sessions[selectedSessionIndex] ?? sessions.sessions[0]
    : undefined
  const configuredServices = stats.status === "ready"
    ? Object.keys(stats.stats.mcpServers)
    : []
  const selectedProfile = profiles.status === "ready"
    ? profiles.profiles[selectedProfileIndex]
    : undefined
  const routerLabel = manualProfileId !== null && selectedProfile?.id === manualProfileId
    ? `manual · ${selectedProfile.name}`
    : router.status === "ready"
      ? router.decision.model
      : router.status === "routing"
        ? "routing"
        : router.status === "idle"
          ? "idle"
          : "unavailable"

  return (
    <box
      width="28%"
      flexDirection="column"
      paddingX={2}
      backgroundColor="#171719"
      border
      borderColor={COLORS.faint}
    >
      <text fg={COLORS.primary} wrapMode="word">
        {selected === undefined ? "New session" : `Session ${selected.id.slice(0, 8)}`}
      </text>
      <text fg={COLORS.muted} wrapMode="word">{repositoryLabel(repository)}</text>
      <text fg={selected === undefined ? COLORS.muted : sessionColor(selected.state)}>
        {selected?.state ?? "ready for a prompt"}
      </text>
      {selected !== undefined && (
        <text fg={COLORS.faint} wrapMode="word">Evidence · {selected.evidenceDirectory}</text>
      )}

      <box height={1} />
      <text fg={COLORS.primary}>Context</text>
      <text fg={COLORS.muted}>
        Out {formatTokenCount(stats.status === "ready" ? stats.stats.tokens.out : null)} · In {formatTokenCount(stats.status === "ready" ? stats.stats.tokens.in : null)}
      </text>

      <box height={1} />
      <text fg={COLORS.primary}>Trust</text>
      <text fg={trustedHostAcknowledged ? COLORS.success : COLORS.warning} wrapMode="word">
        {trustedHostAcknowledged ? "trusted host acknowledged" : "confirmation required · /trust"}
      </text>

      <box height={1} />
      <text fg={COLORS.primary}>Router</text>
      <text fg={router.status === "unavailable" || router.status === "blocked" ? COLORS.warning : COLORS.muted} wrapMode="word">
        LM Studio · {routerLabel}
      </text>
      <text fg={COLORS.muted} wrapMode="word">
        Model · {selectedRouterModel ?? "not selected"}
      </text>
      {routerModels.status === "ready" && routerModels.models.length > 1 && (
        <text fg={COLORS.faint} wrapMode="word">/router-model · {routerModels.models.length} local models</text>
      )}

      <box height={1} />
      <text fg={COLORS.primary}>Agents</text>
      {profiles.status === "unavailable" && <text fg={COLORS.danger}>unavailable</text>}
      {profiles.status === "ready" && profiles.profiles.length === 0 && (
        <text fg={COLORS.muted}>none discovered</text>
      )}
      {profiles.status === "ready" && profiles.profiles.map((profile, index) => {
        const active = sessions.status === "ready"
          ? sessions.sessions.filter(
              (session) => session.profileId === profile.id && isActiveSession(session),
            ).length
          : 0
        return (
          <box key={profile.id} flexDirection="row">
            <text width={2} fg={index === selectedProfileIndex ? COLORS.active : COLORS.faint}>
              {index === selectedProfileIndex ? "›" : " "}
            </text>
            <text width={2} fg={isReadyProfile(profile.readiness) ? COLORS.success : COLORS.muted}>
              {isReadyProfile(profile.readiness) ? "•" : "·"}
            </text>
            <text width={13} fg={COLORS.secondary}>{profile.name}</text>
            <text fg={COLORS.muted}>{active > 0 ? `${active} active` : profile.readiness}</text>
          </box>
        )
      })}

      <box height={1} />
      <text fg={COLORS.primary}>MCP</text>
      {configuredServices.length === 0 && <text fg={COLORS.muted}>not reported</text>}
      {configuredServices.slice(0, 6).map((name) => (
        <text key={name} fg={COLORS.muted}>• {name} configured</text>
      ))}
      {extensions.status === "ready" && (
        <text fg={COLORS.muted}>Extensions · {extensions.extensions.length}</text>
      )}
      {approvals.status === "ready" && (
        <text fg={COLORS.muted}>Approvals · {approvals.approvals.length} pending</text>
      )}

      <box flexGrow={1} />
      <text fg={COLORS.muted} wrapMode="word">
        {controlPlane.status === "ready" ? `${controlPlane.activeSessions} active · ${controlPlane.maxSessions} capacity` : statusSummary(controlPlane).label}
      </text>
      <text fg={COLORS.faint}>/ commands · navigation lives here</text>
    </box>
  )
}

function AgentsSidebar({
  profiles,
  sessions,
  selectedProfileIndex,
  onSelectProfile,
}: {
  profiles: ProfilesState
  sessions: SessionsState
  selectedProfileIndex: number
  onSelectProfile: (index: number) => void
}) {
  return (
    <box
      width="22%"
      flexDirection="column"
      paddingX={1}
      border
      borderColor={COLORS.border}
      title="Overview"
      titleAlignment="right"
      titleColor={COLORS.secondary}
    >
      <text fg={COLORS.primary}>Agents</text>
      {profiles.status === "unavailable" && (
        <text fg={COLORS.danger}>Discovery unavailable</text>
      )}
      {profiles.status === "ready" && profiles.profiles.length === 0 && (
        <text fg={COLORS.faint}>No agent CLIs discovered on PATH.</text>
      )}
      {profiles.status === "ready" && profiles.profiles.map((profile, index) => {
        const active = sessions.status === "ready"
          ? sessions.sessions.filter(
              (session) => session.profileId === profile.id && isActiveSession(session),
            ).length
          : 0
        return (
          <HoverRow
            key={profile.id}
            active={index === selectedProfileIndex}
            onSelect={() => onSelectProfile(index)}
          >
            <text width={2} fg={isReadyProfile(profile.readiness) ? COLORS.success : COLORS.muted}>
              {isReadyProfile(profile.readiness) ? "● " : "○ "}
            </text>
            <text width={13} fg={index === selectedProfileIndex ? COLORS.primary : COLORS.secondary}>
              {profile.name}
            </text>
            <text fg={COLORS.muted}>{active}</text>
          </HoverRow>
        )
      })}
      <box flexGrow={1} />
    </box>
  )
}

function Workspace({
  state,
  view,
  profiles,
  approvals,
  extensions,
  sessions,
  stats,
  selectedSessionIndex,
  sessionOutput,
  chatTurns,
  activeTurnId,
  profileAction,
  profileActionMessage,
  selectedProfileIndex,
  trustedHostAcknowledged,
  sessionAction,
  router,
  sessionMessage,
  approvalIndex,
  approvalAction,
  approvalMessage,
  extensionIndex,
  extensionAction,
  extensionMessage,
  extensionManifestPath,
  customProfile,
  onSelectSession,
  onSelectApproval,
  onSelectExtension,
  onCustomProfileInput,
  onCustomProfileSubmit,
  onCustomProfileCancel,
  onManifestPathInput,
  onManifestPathSubmit,
  onManifestPathCancel,
}: {
  state: ControlPlaneState
  view: ViewName
  profiles: ProfilesState
  sessions: SessionsState
  approvals: ApprovalsState
  extensions: ExtensionsState
  stats: StatsState
  selectedSessionIndex: number
  sessionOutput: SessionOutputState
  chatTurns: ChatTurn[]
  activeTurnId: string | null
  profileAction: ProfileAction | "custom" | null
  profileActionMessage: string | null
  selectedProfileIndex: number
  trustedHostAcknowledged: boolean
  sessionAction: "route" | "launch" | "cancel" | null
  router: RouterDisplayState
  sessionMessage: string | null
  approvalIndex: number
  approvalAction: "approve" | "deny" | null
  approvalMessage: string | null
  extensionIndex: number
  extensionAction: "register" | null
  extensionMessage: string | null
  extensionManifestPath: string | null
  customProfile: CustomProfileDraft | null
  onSelectSession: (index: number) => void
  onSelectApproval: (index: number) => void
  onSelectExtension: (index: number) => void
  onCustomProfileInput: (value: string) => void
  onCustomProfileSubmit: (value: string) => void
  onCustomProfileCancel: () => void
  onManifestPathInput: (value: string) => void
  onManifestPathSubmit: (value: string) => void
  onManifestPathCancel: () => void
}) {
  if (view === "Session") {
    return (
      <SessionTranscript
        state={state}
        sessions={sessions}
        selectedSessionIndex={selectedSessionIndex}
        output={sessionOutput}
        action={sessionAction}
        message={sessionMessage}
        router={router}
        turns={chatTurns}
        activeTurnId={activeTurnId}
      />
    )
  }
  if (view === "Overview") {
    return (
      <box flexDirection="column" gap={1}>
        <StatsBar stats={stats} />
        <OverviewPanel state={state} sessions={sessions} />
      </box>
    )
  }
  if (view === "Sessions") {
    return (
      <SessionsPanel
        state={sessions}
        selectedIndex={selectedSessionIndex}
        output={sessionOutput}
        action={sessionAction}
        message={sessionMessage}
        onSelectSession={onSelectSession}
      />
    )
  }
  if (view === "Approvals") {
    return (
      <ApprovalsPanel
        state={approvals}
        selectedIndex={approvalIndex}
        action={approvalAction}
        message={approvalMessage}
        onSelect={onSelectApproval}
      />
    )
  }
  if (view === "Extensions") {
    return (
      <ExtensionsPanel
        state={extensions}
        selectedIndex={extensionIndex}
        action={extensionAction}
        message={extensionMessage}
        manifestPath={extensionManifestPath}
        onSelect={onSelectExtension}
        onManifestPathInput={onManifestPathInput}
        onManifestPathSubmit={onManifestPathSubmit}
        onManifestPathCancel={onManifestPathCancel}
      />
    )
  }
  if (view === "Profiles") {
    return (
      <Profiles
        state={profiles}
        selectedIndex={selectedProfileIndex}
        action={profileAction}
        message={profileActionMessage}
        customProfile={customProfile}
        onCustomProfileInput={onCustomProfileInput}
        onCustomProfileSubmit={onCustomProfileSubmit}
        onCustomProfileCancel={onCustomProfileCancel}
      />
    )
  }
  return (
    <box flexDirection="column" gap={1}>
      <text fg={COLORS.primary}>{view}</text>
      <text fg={COLORS.muted}>This view is not wired to the local control plane yet.</text>
    </box>
  )
}

const PALETTE_MAX_ROWS = 8

function filterPaletteEntries(
  entries: PaletteEntry[],
  query: string,
): PaletteEntry[] {
  const needle = query.trim().toLowerCase()
  return needle.length === 0
    ? entries
    : entries.filter((entry) =>
        `${entry.label} ${entry.subtitle}`.toLowerCase().includes(needle),
      )
}

function PalettePanel({
  entries,
  query,
  index,
  lastRun,
  onSelect,
}: {
  entries: PaletteEntry[]
  query: string
  index: number
  lastRun: PaletteAction | null
  onSelect: (entry: PaletteEntry) => void
}) {
  const filtered = filterPaletteEntries(entries, query)
  const exactIndex = filtered.findIndex((entry) => entry.label === query.trim().toLowerCase())
  const safeIndex = exactIndex >= 0
    ? exactIndex
    : filtered.length === 0
      ? 0
      : Math.min(index, filtered.length - 1)
  const counter = `(${filtered.length === 0 ? 0 : safeIndex + 1}/${filtered.length})`
  const visible = filtered.slice(0, PALETTE_MAX_ROWS)
  return (
    <box flexDirection="column" border borderColor={COLORS.active} title="Command palette">
      <box height={1} flexDirection="row" gap={1} alignItems="center" paddingX={1}>
        <text fg={COLORS.active}>/</text>
        <text fg={COLORS.primary}>{query}</text>
        <text fg={COLORS.faint}>{counter}</text>
      </box>
      {filtered.length === 0 && <text fg={COLORS.warning} paddingX={1}>No matching commands.</text>}
      {visible.map((entry, entryIndex) => {
        const glyph = lastRun === entry.action ? "[l]" : entry.available ? "[v]" : "[u]"
        const glyphColor =
          lastRun === entry.action
            ? COLORS.success
            : entry.available
              ? COLORS.active
              : COLORS.muted
        return (
          <HoverRow
            key={entry.action}
            height={1}
            active={entryIndex === safeIndex}
            onSelect={() => onSelect(entry)}
          >
            <text width={5} fg={glyphColor}>{glyph}</text>
            <text width={16} fg={entryIndex === safeIndex ? COLORS.primary : COLORS.secondary}>
              {entry.label}
            </text>
            <text fg={entry.available ? COLORS.faint : COLORS.warning}>
              {entry.available ? entry.subtitle : entry.reason ?? entry.subtitle}
            </text>
          </HoverRow>
        )
      })}
      {filtered.length > PALETTE_MAX_ROWS ? (
        <text fg={COLORS.faint} paddingX={1}>+ {filtered.length - PALETTE_MAX_ROWS} more · keep typing · Esc close</text>
      ) : (
        <text fg={COLORS.faint} paddingX={1}>Type to filter · ↑/↓ move · Enter run · Esc close · click runs</text>
      )}
    </box>
  )
}

export function App({
  controlPlane,
  profiles,
  routerModels,
  approvals,
  extensions,
  sessions,
  stats,
  repository,
  onProfileAction,
  onRoute,
  onCustomProfile,
  onApprovalDecision,
  onExtensionRegister,
  onSessionLaunch,
  onSessionCancel,
  onApprovalsRefresh,
  onExtensionsRefresh,
  onSessionsRefresh,
  onSessionOutput,
  onQuit,
}: AppProps) {
  const [view, setView] = useState<ViewName>("Session")
  const [selectedProfileIndex, setSelectedProfileIndex] = useState(0)
  const [manualProfileId, setManualProfileId] = useState<string | null>(null)
  const [profileAction, setProfileAction] = useState<ProfileAction | "custom" | null>(null)
  const [profileActionMessage, setProfileActionMessage] = useState<string | null>(null)
  const [customProfile, setCustomProfile] = useState<CustomProfileDraft | null>(null)
  const [approvalIndex, setApprovalIndex] = useState(0)
  const [approvalAction, setApprovalAction] = useState<"approve" | "deny" | null>(null)
  const [approvalMessage, setApprovalMessage] = useState<string | null>(null)
  const [extensionIndex, setExtensionIndex] = useState(0)
  const [extensionAction, setExtensionAction] = useState<"register" | null>(null)
  const [extensionMessage, setExtensionMessage] = useState<string | null>(null)
  const [extensionManifestPath, setExtensionManifestPath] = useState<string | null>(null)
  const [sessionAction, setSessionAction] = useState<"route" | "launch" | "cancel" | null>(null)
  const [sessionMessage, setSessionMessage] = useState<string | null>(null)
  const [routerState, setRouterState] = useState<RouterDisplayState>({ status: "idle" })
  const [selectedSessionIndex, setSelectedSessionIndex] = useState(0)
  const [sessionOutput, setSessionOutput] = useState<SessionOutputState>({ status: "loading" })
  const outputCursor = useRef<SessionOutputCursor>({ stdout: 0, stderr: 0 })
  const [prompt, setPrompt] = useState("")
  const [promptInputKey, setPromptInputKey] = useState(0)
  const [trustedHostAcknowledged, setTrustedHostAcknowledged] = useState(false)
  const [chatTurns, setChatTurns] = useState<ChatTurn[]>([])
  const [activeTurnId, setActiveTurnId] = useState<string | null>(null)
  const [pendingTrustTurn, setPendingTrustTurn] = useState<ChatTurn | null>(null)
  const turnCounter = useRef(0)
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [paletteQuery, setPaletteQuery] = useState("")
  const [paletteIndex, setPaletteIndex] = useState(0)
  const [lastRun, setLastRun] = useState<PaletteAction | null>(null)
  const paletteOpenRef = useRef(false)
  const [routerModelsState] = useState<RouterModelsState>(
    routerModels ?? {
      status: "unavailable",
      reason: "LM Studio router models are not available in this shell.",
    },
  )
  const [selectedRouterModel, setSelectedRouterModel] = useState<string | null>(
    routerModels?.status === "ready" ? routerModels.activeModel : null,
  )
  const [approvalState, setApprovalState] = useState<ApprovalsState>(
    approvals ?? {
      status: "unavailable",
      reason: "Approval queue is not available in this shell.",
    },
  )
  const [extensionState, setExtensionState] = useState<ExtensionsState>(
    extensions ?? {
      status: "unavailable",
      reason: "Extension registry is not available in this shell.",
    },
  )
  const [profileState, setProfileState] = useState<ProfilesState>(
    profiles ?? {
      status: "unavailable",
      reason: "Profile discovery is not available in this shell.",
    },
  )
  const [sessionState, setSessionState] = useState<SessionsState>(
    sessions ?? {
      status: "unavailable",
      reason: "Session listing is not available in this shell.",
    },
  )
  const [statsState, setStatsState] = useState<StatsState>(
    stats ?? {
      status: "unavailable",
      reason: "Session stats are not available in this shell.",
    },
  )
  const sessionRepository = repository ?? Bun.env.ODESSUS_REPOSITORY ?? process.cwd()
  const selectedSession =
    sessionState.status === "ready"
      ? sessionState.sessions[selectedSessionIndex] ?? sessionState.sessions[0]
      : undefined
  const selectedSessionId = selectedSession?.id
  const manuallySelectedProfile = profileState.status === "ready" && manualProfileId !== null
    ? profileState.profiles.find(
        (profile) => profile.id === manualProfileId && profile.readiness === "connected",
      )
    : undefined

  const selectProfile = (index: number) => {
    setSelectedProfileIndex(index)
    if (profileState.status !== "ready") {
      return
    }
    const profile = profileState.profiles[index]
    setManualProfileId(profile?.readiness === "connected" ? profile.id : null)
  }

  const selectNextRouterModel = () => {
    if (routerModelsState.status !== "ready" || routerModelsState.models.length < 2) {
      setSessionMessage(
        routerModelsState.status === "ready"
          ? "LM Studio exposes only one router model."
          : routerModelsState.reason,
      )
      return
    }
    const current = selectedRouterModel ?? routerModelsState.activeModel
    const currentIndex = current === null ? -1 : routerModelsState.models.indexOf(current)
    const next = routerModelsState.models[(currentIndex + 1) % routerModelsState.models.length]
    setSelectedRouterModel(next)
    setRouterState({ status: "idle" })
    setSessionMessage(`Router model set to ${next}; applies to the next routed turn.`)
  }

  const openPalette = () => {
    paletteOpenRef.current = true
    setPaletteOpen(true)
    setPaletteQuery("")
    setPaletteIndex(0)
    setProfileActionMessage(null)
  }
  const closePalette = () => {
    paletteOpenRef.current = false
    setPaletteOpen(false)
    setPromptInputKey((current) => current + 1)
  }

  useEffect(() => {
    if (onApprovalsRefresh === undefined) {
      return
    }
    let disposed = false
    let inFlight = false
    const refresh = async () => {
      if (inFlight) {
        return
      }
      inFlight = true
      try {
        const next = await onApprovalsRefresh()
        if (!disposed) {
          setApprovalState(next)
        }
      } catch {
        if (!disposed) {
          setApprovalState({ status: "unavailable", reason: "The local approval refresh failed." })
        }
      } finally {
        inFlight = false
      }
    }
    void refresh()
    const timer = setInterval(() => void refresh(), 500)
    return () => {
      disposed = true
      clearInterval(timer)
    }
  }, [onApprovalsRefresh])

  useEffect(() => {
    if (onExtensionsRefresh === undefined) {
      return
    }
    let disposed = false
    let inFlight = false
    const refresh = async () => {
      if (inFlight) {
        return
      }
      inFlight = true
      try {
        const next = await onExtensionsRefresh()
        if (!disposed) {
          setExtensionState(next)
        }
      } catch {
        if (!disposed) {
          setExtensionState({ status: "unavailable", reason: "The local extension refresh failed." })
        }
      } finally {
        inFlight = false
      }
    }
    void refresh()
    const timer = setInterval(() => void refresh(), 500)
    return () => {
      disposed = true
      clearInterval(timer)
    }
  }, [onExtensionsRefresh])

  useEffect(() => {
    if (onSessionsRefresh === undefined) {
      return
    }
    let disposed = false
    let inFlight = false
    const refresh = async () => {
      if (inFlight) {
        return
      }
      inFlight = true
      try {
        const next = await onSessionsRefresh()
        if (!disposed) {
          setSessionState(next)
        }
      } catch {
        if (!disposed) {
          setSessionState({
            status: "unavailable",
            reason: "The local session refresh failed.",
          })
        }
      } finally {
        inFlight = false
      }
    }
    void refresh()
    const timer = setInterval(() => void refresh(), 500)
    return () => {
      disposed = true
      clearInterval(timer)
    }
  }, [onSessionsRefresh])

  useEffect(() => {
    if (sessionState.status !== "ready") {
      setSelectedSessionIndex(0)
      return
    }
    setSelectedSessionIndex((current) =>
      Math.min(current, Math.max(sessionState.sessions.length - 1, 0)),
    )
  }, [sessionState])

  useEffect(() => {
    if (approvalState.status !== "ready") {
      setApprovalIndex(0)
      return
    }
    setApprovalIndex((current) => Math.min(current, Math.max(approvalState.approvals.length - 1, 0)))
  }, [approvalState])

  useEffect(() => {
    if (extensionState.status !== "ready") {
      setExtensionIndex(0)
      return
    }
    setExtensionIndex((current) => Math.min(current, Math.max(extensionState.extensions.length - 1, 0)))
  }, [extensionState])

  useEffect(() => {
    const sessionId = selectedSessionId
    outputCursor.current = { stdout: 0, stderr: 0 }
    if (view !== "Session" && view !== "Sessions") {
      return
    }
    if (sessionId === undefined || onSessionOutput === undefined) {
      setSessionOutput({
        status: "unavailable",
        reason: "Live output is not available in this shell.",
      })
      return
    }

    let disposed = false
    let inFlight = false
    setSessionOutput({ status: "loading" })
    const poll = async () => {
      if (inFlight) {
        return
      }
      inFlight = true
      try {
        const next = await onSessionOutput(sessionId, outputCursor.current)
        if (disposed) {
          return
        }
        if (next.status !== "ready") {
          setSessionOutput(next)
          return
        }
        if (next.page.sessionId !== sessionId) {
          setSessionOutput({
            status: "unavailable",
            reason: "The local control plane returned output for another session.",
          })
          return
        }
        outputCursor.current = next.page.cursor
        setSessionOutput((current) => {
          if (current.status !== "ready" || current.page.sessionId !== sessionId) {
            return next
          }
          return {
            status: "ready",
            page: {
              ...next.page,
              stdout: current.page.stdout + next.page.stdout,
              stderr: current.page.stderr + next.page.stderr,
            },
          }
        })
      } catch {
        if (!disposed) {
          setSessionOutput({
            status: "unavailable",
            reason: "The local session output request failed.",
          })
        }
      } finally {
        inFlight = false
      }
    }
    void poll()
    const timer = setInterval(() => void poll(), 500)
    return () => {
      disposed = true
      clearInterval(timer)
    }
  }, [onSessionOutput, selectedSessionId, view])

  const updateSession = (session: ManagedSession, select = false) => {
    if (select) {
      setSelectedSessionIndex(0)
    }
    setSessionState((current) => {
      if (current.status !== "ready") {
        return { status: "ready", sessions: [session] }
      }
      const existing = current.sessions.some((item) => item.id === session.id)
      return {
        status: "ready",
        sessions: existing
          ? current.sessions.map((item) => (item.id === session.id ? session : item))
          : [session, ...current.sessions],
      }
    })
  }

  const launchRefusalReason: string | undefined = (() => {
    if (sessionAction !== null) {
      return "a session action is already in flight"
    }
    if (!trustedHostAcknowledged) {
      return "type /trust to confirm trusted-host access"
    }
    if (profileState.status !== "ready") {
      return "connect an agent profile first"
    }
    if (onRoute !== undefined) {
      if (!profileState.profiles.some((profile) => profile.readiness === "connected")) {
        return "connect an agent profile first"
      }
    } else if (profileState.profiles[selectedProfileIndex] === undefined) {
      return "connect an agent profile first"
    }
    if (prompt.trim().length === 0) {
      return "type a prompt first"
    }
    if (onSessionLaunch === undefined) {
      return "launch unavailable in this shell"
    }
    return undefined
  })()

  const updateTurn = (turnId: string, patch: Partial<ChatTurn>) => {
    setChatTurns((current) => current.map((turn) => (
      turn.id === turnId ? { ...turn, ...patch } : turn
    )))
  }

  const submitSession = (value: string, trustConfirmed = false) => {
    if (paletteOpenRef.current || sessionAction !== null) {
      return
    }
    const text = value.trim()
    if (text.length === 0) {
      setSessionMessage("Describe what you want to build before launching.")
      return
    }
    const selectedProfile = manuallySelectedProfile ?? (
      profileState.status === "ready" ? profileState.profiles[selectedProfileIndex] : undefined
    )
    if (onRoute === undefined && selectedProfile === undefined) {
      setSessionMessage("Connect an agent profile before launching a session.")
      return
    }
    if (onRoute !== undefined && (
      profileState.status !== "ready" ||
      !profileState.profiles.some((profile) => profile.readiness === "connected")
    )) {
      setSessionMessage("Connect an agent profile before routing a session.")
      return
    }
    if (onSessionLaunch === undefined) {
      setSessionMessage("Session launch is not available in this shell.")
      return
    }

    const pending = trustConfirmed && pendingTrustTurn?.prompt === text
      ? pendingTrustTurn
      : undefined
    const turn = pending ?? {
      id: `turn-${turnCounter.current++}`,
      prompt: text,
      status: "launching" as const,
    }
    if (pending === undefined) {
      setChatTurns((current) => [...current.slice(-7), turn])
    } else {
      updateTurn(turn.id, { status: "launching", message: undefined })
      setPendingTrustTurn(null)
    }
    setActiveTurnId(turn.id)

    if (!trustedHostAcknowledged && !trustConfirmed) {
      const trustTurn: ChatTurn = { ...turn, status: "awaiting_trust" }
      setChatTurns((current) => pending === undefined
        ? [...current.slice(0, -1), trustTurn]
        : current.map((item) => item.id === turn.id ? trustTurn : item))
      setPendingTrustTurn(trustTurn)
      setSessionMessage(null)
      setPrompt("")
      setPromptInputKey((current) => current + 1)
      return
    }

    const launch = async (
      profileId: string,
      routerDecision?: RouterDecision,
      profileName?: string,
    ) => {
      setSessionAction("launch")
      updateTurn(turn.id, { status: "launching", message: undefined })
      try {
        const result = await onSessionLaunch({
          profileId,
          repository: sessionRepository,
          prompt: text,
          trustedHostConfirmation: true,
          routerDecision,
        })
        if (result.status === "ready") {
          updateSession(result.session, true)
          const turnStatus = result.session.state === "completed"
            ? "completed"
            : result.session.state === "failed" || result.session.state === "cancelled"
              ? "failed"
              : "running"
          updateTurn(turn.id, {
            status: turnStatus,
            sessionId: result.session.id,
            profileName,
            routerModel: routerDecision?.model,
            message: `Session ${result.session.state}; isolation: ${result.session.isolationMode}.`,
          })
          setSessionMessage(`Session ${result.session.state}; isolation: ${result.session.isolationMode}.`)
        } else {
          updateTurn(turn.id, { status: "failed", message: result.reason })
          setSessionMessage(result.reason)
          if (result.session !== undefined) {
            updateSession(result.session)
          }
        }
      } catch {
        updateTurn(turn.id, { status: "failed", message: "The local session launch failed." })
        setSessionMessage("The local session launch failed.")
      }
    }

    setSessionMessage(null)
    setPrompt("")
    setPromptInputKey((current) => current + 1)
    if (manuallySelectedProfile !== undefined) {
      setRouterState({ status: "idle" })
      void launch(manuallySelectedProfile.id, undefined, manuallySelectedProfile.name).finally(() => {
        setSessionAction(null)
      })
      return
    }
    if (onRoute !== undefined) {
      setSessionAction("route")
      updateTurn(turn.id, { status: "routing" })
      setRouterState({ status: "routing" })
      void onRoute(sessionRepository, text, selectedRouterModel ?? undefined)
        .then(async (result) => {
          if (result.status !== "ready") {
            updateTurn(turn.id, { status: "failed", message: result.reason })
            setRouterState(result)
            setSessionMessage(result.reason)
            return
          }
          setRouterState(result)
          setSelectedRouterModel(result.decision.model)
          updateTurn(turn.id, { routerModel: result.decision.model })
          if (profileState.status === "ready") {
            const nextIndex = profileState.profiles.findIndex(
              (profile) => profile.id === result.profile.id,
            )
            if (nextIndex >= 0) {
              setSelectedProfileIndex(nextIndex)
              setManualProfileId(null)
            }
          }
          await launch(result.profile.id, result.decision, result.profile.name)
        })
        .catch(() => {
          updateTurn(turn.id, { status: "failed", message: "The local router request failed." })
          setRouterState({ status: "unavailable", reason: "The local router request failed." })
          setSessionMessage("The local router request failed.")
        })
        .finally(() => {
          setSessionAction(null)
        })
      return
    }

    setRouterState({ status: "idle" })
    void launch(selectedProfile?.id ?? "").finally(() => {
      setSessionAction(null)
    })
  }

  const acknowledgeTrust = () => {
    setTrustedHostAcknowledged(true)
    const pending = pendingTrustTurn
    if (pending !== null) {
      setSessionMessage("Trusted-host access acknowledged. Launching the pending turn…")
      setPendingTrustTurn(null)
      submitSession(pending.prompt, true)
      return
    }
    setSessionMessage("Trusted-host access acknowledged. Your next turn can run locally.")
  }

  const cancelSelectedSession = () => {
    if (sessionAction !== null) {
      return
    }
    if (onSessionCancel === undefined || sessionState.status !== "ready") {
      setSessionMessage("No cancellable session is available.")
      return
    }
    const preferred = sessionState.sessions[selectedSessionIndex]
    const selected =
      preferred !== undefined && isActiveSession(preferred)
        ? preferred
        : sessionState.sessions.find(isActiveSession)
    if (selected === undefined) {
      setSessionMessage("No active managed session is available to cancel.")
      return
    }
    setSessionAction("cancel")
    setSessionMessage(null)
    void onSessionCancel(selected.id, "operator requested cancellation")
      .then((result) => {
        if (result.status === "ready") {
          updateSession(result.session)
          setSessionMessage("Session cancelled and process cleanup requested.")
        } else {
          setSessionMessage(result.reason)
        }
      })
      .catch(() => {
        setSessionMessage("The local session cancellation failed.")
      })
      .finally(() => {
        setSessionAction(null)
      })
  }

  const beginCustomProfile = () => {
    setView("Profiles")
    setCustomProfile({ stage: "path", path: "", value: "" })
    setProfileActionMessage(null)
  }

  const submitCustomProfile = (value: string) => {
    const draft = customProfile
    if (draft === null) {
      return
    }
    if (draft.stage === "path") {
      if (!value.trim().startsWith("/")) {
        setProfileActionMessage("Custom executable path must be absolute.")
        return
      }
      setCustomProfile({ stage: "args", path: value.trim(), value: "" })
      setProfileActionMessage("Enter launch argv with the {prompt} placeholder.")
      return
    }
    // ponytail: whitespace tokenization; add a quoted-argv editor if flags need spaces.
    const launchArgs = value.trim().split(/\s+/).filter(Boolean)
    if (!launchArgs.some((argument) => argument.includes("{prompt}"))) {
      setProfileActionMessage("Launch argv must contain the {prompt} placeholder.")
      return
    }
    if (onCustomProfile === undefined) {
      setProfileActionMessage("Custom profile registration is not available in this shell.")
      return
    }
    setProfileAction("custom")
    setProfileActionMessage(null)
    void onCustomProfile(draft.path, launchArgs)
      .then((result) => {
        if (result.status === "ready") {
          setProfileState((current) => {
            const nextProfile = result.profile
            if (current.status !== "ready") {
              return { status: "ready", profiles: [nextProfile] }
            }
            const existing = current.profiles.some((profile) => profile.id === nextProfile.id)
            return {
              status: "ready",
              profiles: existing
                ? current.profiles.map((profile) => profile.id === nextProfile.id ? nextProfile : profile)
                : [...current.profiles, nextProfile],
            }
          })
          setProfileActionMessage("Custom profile registered; probe it before connecting.")
          setCustomProfile(null)
        } else {
          setProfileActionMessage(result.reason)
        }
      })
      .catch(() => {
        setProfileActionMessage("The local custom profile registration failed.")
      })
      .finally(() => {
        setProfileAction(null)
      })
  }

  const decideSelectedApproval = (decision: "approve" | "deny") => {
    if (approvalAction !== null || onApprovalDecision === undefined || approvalState.status !== "ready") {
      setApprovalMessage(
        onApprovalDecision === undefined
          ? "Approval actions are not available in this shell."
          : "No pending approval action is available.",
      )
      return
    }
    const selected = approvalState.approvals[approvalIndex]
    if (selected === undefined) {
      setApprovalMessage("No pending approval is selected.")
      return
    }
    setApprovalAction(decision)
    setApprovalMessage(null)
    void onApprovalDecision(
      selected.id,
      decision,
      decision === "approve" ? "approved for the displayed scope" : "denied by local operator",
    )
      .then((result) => {
        if (result.status === "ready") {
          setApprovalMessage(`Approval ${result.message}.`)
          if (onApprovalsRefresh !== undefined) {
            void onApprovalsRefresh().then(setApprovalState).catch(() => undefined)
          }
        } else {
          setApprovalMessage(result.reason)
        }
      })
      .catch(() => {
        setApprovalMessage("The local approval action failed.")
      })
      .finally(() => {
        setApprovalAction(null)
      })
  }

  const submitExtensionRegistration = (value: string) => {
    if (onExtensionRegister === undefined) {
      setExtensionMessage("Extension registration is not available in this shell.")
      return
    }
    if (!value.trim().startsWith("/")) {
      setExtensionMessage("Manifest path must be absolute.")
      return
    }
    setExtensionAction("register")
    setExtensionMessage(null)
    void onExtensionRegister(value.trim())
      .then((result) => {
        if (result.status === "ready") {
          setExtensionMessage(`Extension ${result.message}.`)
          setExtensionManifestPath(null)
          if (onExtensionsRefresh !== undefined) {
            void onExtensionsRefresh().then(setExtensionState).catch(() => undefined)
          }
        } else {
          setExtensionMessage(result.reason)
        }
      })
      .catch(() => {
        setExtensionMessage("The local extension registration failed.")
      })
      .finally(() => {
        setExtensionAction(null)
      })
  }

  const paletteEntries: PaletteEntry[] = (() => {
    const readyProfiles =
      profileState.status === "ready"
        ? profileState.profiles.filter((profile) => profile.readiness === "connected")
        : []
    const selectedProfile = manuallySelectedProfile ?? (
      profileState.status === "ready"
        ? profileState.profiles[selectedProfileIndex]
        : undefined
    )
    return [
      {
        action: "session-launch",
        label: "session-launch",
        subtitle: `${selectedProfile?.name ?? "no profile"} · ${sessionRepository}`,
        available: launchRefusalReason === undefined,
        reason: launchRefusalReason,
      },
      { action: "profiles", label: "profiles", subtitle: "discovery, probe, connect", available: true },
      { action: "sessions", label: "sessions", subtitle: "managed-session list and detail", available: true },
      { action: "overview", label: "overview", subtitle: "capacity, backend, MCP summary", available: true },
      { action: "session", label: "session", subtitle: "back to the launch home", available: true },
      { action: "approvals", label: "approvals", subtitle: "open the pending-approval queue", available: true },
      { action: "extensions", label: "extensions", subtitle: "open the extension registry", available: true },
      {
        action: "profile-select",
        label: "profile-select",
        subtitle: "switch launch target",
        available: readyProfiles.length > 1,
        reason: readyProfiles.length === 0 ? "no ready profile" : "only one ready profile",
      },
      {
        action: "trust",
        label: "trust",
        subtitle: "acknowledge trusted-host access",
        available: !trustedHostAcknowledged,
        reason: "already acknowledged",
      },
      {
        action: "cancel",
        label: "cancel",
        subtitle: "cancel the active supervised turn",
        available: sessionState.status === "ready" && sessionState.sessions.some(isActiveSession),
        reason: "no active session",
      },
      {
        action: "auto-route",
        label: "auto-route",
        subtitle: "let LM Studio choose the agent",
        available: manualProfileId !== null,
        reason: "LM Studio already chooses",
      },
      {
        action: "router-model",
        label: "router-model",
        subtitle: selectedRouterModel ?? "choose the LM Studio model",
        available: routerModelsState.status === "ready" && routerModelsState.models.length > 1,
        reason: routerModelsState.status === "ready" ? "only one local model" : routerModelsState.reason,
      },
      { action: "quit", label: "quit", subtitle: "exit Odessus", available: true },
    ]
  })()

  const runPaletteEntry = (entry: PaletteEntry) => {
    setLastRun(entry.action)
    if (entry.action === "overview" && entry.available) {
      setView("Overview")
      setProfileActionMessage(null)
      closePalette()
      return
    }
    const nextView = PALETTE_VIEWS[entry.action]
    if (nextView !== undefined) {
      setView(nextView)
      setProfileActionMessage(null)
      closePalette()
      return
    }
    if (entry.action === "session-launch") {
      closePalette()
      submitSession(prompt)
      return
    }
    if (entry.action === "trust") {
      closePalette()
      acknowledgeTrust()
      return
    }
    if (entry.action === "cancel") {
      closePalette()
      cancelSelectedSession()
      return
    }
    if (entry.action === "auto-route") {
      setManualProfileId(null)
      setSessionMessage("LM Studio will choose the next connected agent.")
      closePalette()
      return
    }
    if (entry.action === "router-model") {
      selectNextRouterModel()
      closePalette()
      return
    }
    if (entry.action === "profile-select") {
      const readyProfiles =
        profileState.status === "ready"
          ? profileState.profiles.filter((profile) => profile.readiness === "connected")
          : []
      if (readyProfiles.length > 1) {
        const next = readyProfiles.find(
          (profile) =>
            profileState.status === "ready" &&
            profileState.profiles.indexOf(profile) > selectedProfileIndex &&
            isReadyProfile(profile.readiness),
        )
        const target = next ?? readyProfiles[0]
        if (target !== undefined && profileState.status === "ready") {
          selectProfile(profileState.profiles.indexOf(target))
        }
      }
      closePalette()
      return
    }
    if (entry.action === "quit") {
      closePalette()
      onQuit?.()
      return
    }
    closePalette()
  }

  const handlePaletteKey = (name: string) => {
    if (name === "escape") {
      closePalette()
      return
    }
    if (name === "return") {
      const needle = paletteQuery.trim().toLowerCase()
      const filtered =
        needle.length === 0
          ? paletteEntries
          : paletteEntries.filter((entry) =>
              `${entry.label} ${entry.subtitle}`.toLowerCase().includes(needle),
            )
      const exact = filtered.find((candidate) => candidate.label === needle)
      const entry = exact ?? filtered[Math.min(paletteIndex, filtered.length - 1)]
      if (entry !== undefined) {
        runPaletteEntry(entry)
      }
      return
    }
    if (name === "up" || name === "down") {
      const needle = paletteQuery.trim().toLowerCase()
      const count =
        needle.length === 0
          ? paletteEntries.length
          : paletteEntries.filter((entry) =>
              `${entry.label} ${entry.subtitle}`.toLowerCase().includes(needle),
            ).length
      if (count === 0) {
        return
      }
      const direction = name === "up" ? -1 : 1
      setPaletteIndex((current) => (current + direction + count) % count)
      return
    }
    if (name === "backspace") {
      setPaletteQuery((current) => current.slice(0, -1))
      setPaletteIndex(0)
      return
    }
    if (name.length === 1 && name !== "/") {
      setPaletteQuery((current) => current + name)
      setPaletteIndex(0)
    }
  }

  useKeyboard((event) => {
    // The global channel owns palette keys (escape never reaches a focused input).
    if (paletteOpenRef.current) {
      handlePaletteKey(event.name)
      return
    }
    if (event.name === "/") {
      if (customProfile !== null || extensionManifestPath !== null) {
        return
      }
      openPalette()
      return
    }
    if (view === "Session" || view === "Overview") {
      return
    }
    if (view === "Approvals") {
      if (approvalState.status !== "ready" || approvalAction !== null) {
        return
      }
      if (event.name === "up" || event.name === "down") {
        const direction = event.name === "up" ? -1 : 1
        if (approvalState.approvals.length > 0) {
          setApprovalIndex((current) =>
            (current + direction + approvalState.approvals.length) % approvalState.approvals.length,
          )
        }
      } else if (event.name === "a") {
        decideSelectedApproval("approve")
      } else if (event.name === "d") {
        decideSelectedApproval("deny")
      }
      return
    }
    if (view === "Extensions") {
      if (
        extensionState.status !== "ready" ||
        extensionAction !== null ||
        extensionManifestPath !== null
      ) {
        return
      }
      if (event.name === "up" || event.name === "down") {
        const direction = event.name === "up" ? -1 : 1
        if (extensionState.status === "ready" && extensionState.extensions.length > 0) {
          setExtensionIndex((current) =>
            (current + direction + extensionState.extensions.length) % extensionState.extensions.length,
          )
        }
      } else if (event.name === "r") {
        setExtensionManifestPath("")
        setExtensionMessage(null)
      }
      return
    }
    if (view === "Sessions") {
      if (sessionState.status !== "ready" || sessionState.sessions.length === 0) {
        return
      }
      if (event.name === "up" || event.name === "down") {
        const direction = event.name === "up" ? -1 : 1
        setSelectedSessionIndex((current) =>
          (current + direction + sessionState.sessions.length) % sessionState.sessions.length,
        )
        return
      }
      return
    }
    if (view !== "Profiles") {
      return
    }
    if (customProfile !== null) {
      return
    }
    if (event.name === "r") {
      if (profileState.status === "ready") {
        beginCustomProfile()
      }
      return
    }
    if (
      profileState.status !== "ready" ||
      profileState.profiles.length === 0 ||
      profileAction !== null ||
      onProfileAction === undefined
    ) {
      return
    }

    if (event.name === "up" || event.name === "down") {
      const direction = event.name === "up" ? -1 : 1
      const nextIndex = (selectedProfileIndex + direction + profileState.profiles.length) % profileState.profiles.length
      selectProfile(nextIndex)
      setProfileActionMessage(null)
      return
    }
    const selected = profileState.profiles[selectedProfileIndex]
    if (selected === undefined || (event.name !== "p" && event.name !== "c")) {
      return
    }

    const requestedAction: ProfileAction = event.name === "p" ? "probe" : "connect"
    setProfileAction(requestedAction)
    setProfileActionMessage(null)
    void onProfileAction(selected.id, requestedAction)
      .then((result) => {
        if (result.status === "ready") {
          setProfileState((current) => {
            if (current.status !== "ready") {
              return current
            }
            return {
              status: "ready",
              profiles: current.profiles.map((profile) =>
                profile.id === result.profile.id ? result.profile : profile,
              ),
            }
          })
          setProfileActionMessage(
            requestedAction === "probe"
              ? "Executable probe passed. Press c to confirm this local profile."
              : "Profile connected locally. Provider authentication remains unverified.",
          )
        } else {
          setProfileActionMessage(result.reason)
        }
      })
      .catch(() => {
        setProfileActionMessage("The local profile action failed.")
      })
      .finally(() => {
        setProfileAction(null)
      })
  })

  return (
    <box width="100%" height="100%" flexDirection="row" gap={1} padding={1} backgroundColor={COLORS.canvas}>
      <box
        flexGrow={1}
        flexDirection="column"
        border
        borderColor={view === "Session" ? COLORS.faint : COLORS.border}
        title={view === "Session" ? "Odessus" : view}
        titleAlignment="center"
        titleColor={COLORS.secondary}
        paddingX={2}
        paddingTop={1}
      >
        {view === "Session" ? (
          <box height={1} flexDirection="row" gap={1}>
            <text fg={COLORS.muted}>{repositoryLabel(sessionRepository)}</text>
            <text fg={statusSummary(controlPlane).color}>{statusSummary(controlPlane).label}</text>
          </box>
        ) : (
          <box height={1} flexDirection="row" gap={1}>
            <text fg={COLORS.muted}>Odessus · /{view.toLowerCase()} · / for commands</text>
            <text fg={COLORS.muted}>
              Extensions {extensionState.status === "ready" ? extensionState.extensions.length : "—"} · Approvals {approvalState.status === "ready" ? approvalState.approvals.length : controlPlane.status === "ready" ? controlPlane.pendingApprovals : "—"}
            </text>
          </box>
        )}
        <box flexGrow={1} flexDirection="column">
          <Workspace
            state={controlPlane}
            view={view}
            profiles={profileState}
            approvals={approvalState}
            extensions={extensionState}
            sessions={sessionState}
            stats={statsState}
            selectedSessionIndex={selectedSessionIndex}
            sessionOutput={sessionOutput}
            chatTurns={chatTurns}
            activeTurnId={activeTurnId}
            profileAction={profileAction}
            profileActionMessage={profileActionMessage}
            selectedProfileIndex={selectedProfileIndex}
            trustedHostAcknowledged={trustedHostAcknowledged}
            sessionAction={sessionAction}
            router={routerState}
            sessionMessage={sessionMessage}
            approvalIndex={approvalIndex}
            approvalAction={approvalAction}
            approvalMessage={approvalMessage}
            extensionIndex={extensionIndex}
            extensionAction={extensionAction}
            extensionMessage={extensionMessage}
            extensionManifestPath={extensionManifestPath}
            customProfile={customProfile}
            onSelectSession={setSelectedSessionIndex}
            onSelectApproval={setApprovalIndex}
            onSelectExtension={setExtensionIndex}
            onCustomProfileInput={(value) => setCustomProfile((current) => current === null ? current : { ...current, value })}
            onCustomProfileSubmit={submitCustomProfile}
            onCustomProfileCancel={() => setCustomProfile(null)}
            onManifestPathInput={setExtensionManifestPath}
            onManifestPathSubmit={submitExtensionRegistration}
            onManifestPathCancel={() => setExtensionManifestPath(null)}
          />
        </box>
        {paletteOpen ? (
          <box
            height={
              Math.max(
                Math.min(
                  filterPaletteEntries(paletteEntries, paletteQuery).length,
                  PALETTE_MAX_ROWS,
                ),
                1,
              ) + 4
            }
          >
            <PalettePanel
              entries={paletteEntries}
              query={paletteQuery}
              index={paletteIndex}
              lastRun={lastRun}
              onSelect={(entry) => runPaletteEntry(entry)}
            />
          </box>
        ) : view === "Session" ? (
          <box flexDirection="column" height={4} border borderColor={trustedHostAcknowledged ? COLORS.input : COLORS.warning} paddingX={1}>
            <input
              key={promptInputKey}
              width="100%"
              placeholder={pendingTrustTurn !== null
                ? "Type /trust to continue…"
                : sessionAction !== null
                  ? "Working…"
                  : "Ask Odessus what to build, fix, or check…"}
              value={prompt}
              onInput={(value) => {
                if (!paletteOpenRef.current) {
                  setPrompt(value)
                }
              }}
              // OpenTUI's intrinsic `input` type intersects its string callback with DOM's submit event.
              onSubmit={submitSession as never}
              focused
            />
            <text fg={trustedHostAcknowledged ? COLORS.success : COLORS.warning}>
              {trustedHostAcknowledged ? "/ commands · trusted host acknowledged" : "/ commands · type /trust before the first turn"}
            </text>
          </box>
        ) : null}
        {view === "Session" ? (
          <text fg={COLORS.muted}>Enter send · / navigate · Esc close commands</text>
        ) : (
          <text fg={COLORS.muted}>/ navigate · ↑/↓ select · Esc close commands</text>
        )}
      </box>
      {view === "Session" ? (
        <SessionContext
          controlPlane={controlPlane}
          profiles={profileState}
          approvals={approvalState}
          extensions={extensionState}
          sessions={sessionState}
          stats={statsState}
          repository={sessionRepository}
          router={routerState}
          routerModels={routerModelsState}
          selectedRouterModel={selectedRouterModel}
          trustedHostAcknowledged={trustedHostAcknowledged}
          selectedSessionIndex={selectedSessionIndex}
          selectedProfileIndex={selectedProfileIndex}
          manualProfileId={manualProfileId}
        />
      ) : (
        <AgentsSidebar
          profiles={profileState}
          sessions={sessionState}
          selectedProfileIndex={selectedProfileIndex}
          onSelectProfile={selectProfile}
        />
      )}
    </box>
  )
}