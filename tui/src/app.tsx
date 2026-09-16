import { useKeyboard } from "@opentui/react"
import { useEffect, useRef, useState, type ReactNode } from "react"

import {
  type HostBackendReadiness,
  type ManagedSession,
  type ProfileAction,
  type ProfileActionResult,
  type ProfilesState,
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
  sessions?: SessionsState
  stats?: StatsState
  repository?: string
  onProfileAction?: (
    profileId: string,
    action: ProfileAction,
  ) => Promise<ProfileActionResult>
  onSessionLaunch?: (
    request: SessionLaunchRequest,
  ) => Promise<SessionMutationResult>
  onSessionCancel?: (
    sessionId: string,
    reason: string,
  ) => Promise<SessionMutationResult>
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

type PaletteAction =
  | "session-launch"
  | "profiles"
  | "sessions"
  | "overview"
  | "session"
  | "approvals"
  | "extensions"
  | "profile-select"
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

const VIEW_KEYS: Record<string, ViewName> = {
  f1: "Session",
  f2: "Overview",
  f3: "Approvals",
  f4: "Extensions",
  f5: "Sessions",
}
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

const OUTPUT_TAIL_CHARS = 3_000

function outputTail(value: string): string {
  if (value.length <= OUTPUT_TAIL_CHARS) {
    return value
  }
  return `…${value.slice(-OUTPUT_TAIL_CHARS)}`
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
  const stdout = outputTail(state.page.stdout).replace(/\s*\n\s*/g, " ")
  const stderr = outputTail(state.page.stderr).replace(/\s*\n\s*/g, " ")
  const output = [
    stdout ? `stdout: ${stdout}` : "",
    stderr ? `stderr: ${stderr}` : "",
    !stdout && !stderr ? "No output yet." : "",
    !state.page.complete ? "Live output · refreshing locally" : "",
  ].filter(Boolean).join("\n")
  return (
    <box flexDirection="column">
      <text fg={COLORS.secondary} wrapMode="word">{output}</text>
      {state.page.outputTruncated && <text fg={COLORS.warning}>Output bounded; additional bytes were discarded.</text>}
    </box>
  )
}

function HomePanel({
  state,
  sessions,
  output,
  trustedHostAcknowledged,
  action,
  message,
}: {
  state: ControlPlaneState
  sessions: SessionsState
  output: SessionOutputState
  trustedHostAcknowledged: boolean
  action: "launch" | "cancel" | null
  message: string | null
}) {
  const selected = sessions.status === "ready" ? sessions.sessions[0] : undefined
  return (
    <box flexDirection="column" flexGrow={1}>
      <box flexGrow={1} flexDirection="column">
        {state.status === "unavailable" && (
          <box flexGrow={1} flexDirection="column" justifyContent="center" alignItems="center">
            <text fg={COLORS.danger}>Session controls unavailable</text>
            <text fg={COLORS.secondary} wrapMode="word">{state.reason}</text>
            <text fg={COLORS.muted} wrapMode="word">Odessus is fail-closed until the local control plane is ready.</text>
          </box>
        )}
        {state.status === "connecting" && (
          <box flexGrow={1} flexDirection="column" justifyContent="center" alignItems="center">
            <LoadingRow label="Preparing local session plane…" color={COLORS.warning} />
            <text fg={COLORS.muted}>Local stdio only</text>
          </box>
        )}
        {state.status === "ready" && selected !== undefined && (
          <box flexDirection="column" gap={1} flexGrow={1}>
            <box flexDirection="row" gap={1}>
              <text fg={sessionColor(selected.state)}>Session {selected.state}</text>
              <text fg={COLORS.muted}>isolation: {selected.isolationMode}</text>
              <text fg={COLORS.faint}>{selected.profileId}</text>
            </box>
            <box flexGrow={1} flexDirection="column" paddingX={1} border borderColor={COLORS.faint} title="Output">
              <scrollbox flexGrow={1} width="100%">
                <SessionOutput state={output} sessionId={selected.id} />
              </scrollbox>
            </box>
          </box>
        )}
      </box>
      {(selected !== undefined || trustedHostAcknowledged || action !== null || message !== null) && (
        <text fg={trustedHostAcknowledged ? COLORS.success : COLORS.warning}>
          Trusted-host acknowledgement: {trustedHostAcknowledged ? "YES" : "NO · press F6"}
        </text>
      )}
      {message !== null && <text fg={COLORS.primary} wrapMode="word">{message}</text>}
      {(selected !== undefined || action !== null) && (
        <text fg={COLORS.muted}>{action === null ? "trusted host · local" : ""}</text>
      )}
      {action !== null && <LoadingRow label={action === "launch" ? "Launching…" : "Cancelling…"} color={COLORS.warning} />}
    </box>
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
  action: "launch" | "cancel" | null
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
        <text fg={COLORS.muted}>Use F1 to launch a trusted-host session.</text>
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
      {action !== null && <LoadingRow label={action === "cancel" ? "Cancelling…" : "Launching…"} color={COLORS.warning} />}
      {message !== null && <text fg={COLORS.primary} wrapMode="word">{message}</text>}
      <text fg={COLORS.muted}>↑/↓ select · F7 cancel · F1 launch</text>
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

function Profiles({
  state,
  selectedIndex,
  action,
  message,
}: {
  state: ProfilesState
  selectedIndex: number
  action: ProfileAction | null
  message: string | null
}) {
  if (state.status === "unavailable") {
    return (
      <box flexDirection="column" gap={1}>
        <text fg={COLORS.danger}>Profile discovery unavailable</text>
        <text fg={COLORS.secondary} wrapMode="word">{state.reason}</text>
      </box>
    )
  }

  if (state.profiles.length === 0) {
    return (
      <box flexDirection="column" gap={1}>
        <text fg={COLORS.primary}>No known agent CLIs found</text>
        <text fg={COLORS.muted}>Discovery checks only pi, opencode, codex, and claude on PATH.</text>
      </box>
    )
  }

  const selected = state.profiles[selectedIndex]
  return (
    <box flexDirection="column" gap={1}>
      <text fg={COLORS.primary}>Agent CLI profiles</text>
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
        <LoadingRow label={action === "probe" ? "Probing executable…" : "Saving connected profile…"} color={COLORS.warning} />
      )}
      {message !== null && <text fg={COLORS.primary} wrapMode="word">{message}</text>}
      <text fg={COLORS.muted}>↑/↓ select · p probe · c connect</text>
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
        Active {stats.stats.activeSessions}/{stats.stats.maxSessions} · Approvals {stats.stats.pendingApprovals} · Backend {backendLabel}
      </text>
      <text fg={COLORS.muted}>
        MCP (configured) {mcp || "—"} · {sessionCounts || "no sessions"} · Out {formatTokenCount(stats.stats.tokens.out)} · In {formatTokenCount(stats.stats.tokens.in)}
      </text>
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
  sessions,
  stats,
  selectedSessionIndex,
  sessionOutput,
  profileAction,
  profileActionMessage,
  selectedProfileIndex,
  trustedHostAcknowledged,
  sessionAction,
  sessionMessage,
  onSelectSession,
}: {
  state: ControlPlaneState
  view: ViewName
  profiles: ProfilesState
  sessions: SessionsState
  stats: StatsState
  selectedSessionIndex: number
  sessionOutput: SessionOutputState
  profileAction: ProfileAction | null
  profileActionMessage: string | null
  selectedProfileIndex: number
  trustedHostAcknowledged: boolean
  sessionAction: "launch" | "cancel" | null
  sessionMessage: string | null
  onSelectSession: (index: number) => void
}) {
  if (view === "Session") {
    return (
      <HomePanel
        state={state}
        sessions={sessions}
        output={sessionOutput}
        trustedHostAcknowledged={trustedHostAcknowledged}
        action={sessionAction}
        message={sessionMessage}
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
  if (view === "Profiles") {
    return (
      <Profiles
        state={profiles}
        selectedIndex={selectedProfileIndex}
        action={profileAction}
        message={profileActionMessage}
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
  const safeIndex = filtered.length === 0 ? 0 : Math.min(index, filtered.length - 1)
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
  sessions,
  stats,
  repository,
  onProfileAction,
  onSessionLaunch,
  onSessionCancel,
  onSessionsRefresh,
  onSessionOutput,
  onQuit,
}: AppProps) {
  const [view, setView] = useState<ViewName>("Session")
  const [selectedProfileIndex, setSelectedProfileIndex] = useState(0)
  const [profileAction, setProfileAction] = useState<ProfileAction | null>(null)
  const [profileActionMessage, setProfileActionMessage] = useState<string | null>(null)
  const [sessionAction, setSessionAction] = useState<"launch" | "cancel" | null>(null)
  const [sessionMessage, setSessionMessage] = useState<string | null>(null)
  const [selectedSessionIndex, setSelectedSessionIndex] = useState(0)
  const [sessionOutput, setSessionOutput] = useState<SessionOutputState>({ status: "loading" })
  const outputCursor = useRef<SessionOutputCursor>({ stdout: 0, stderr: 0 })
  const [prompt, setPrompt] = useState("")
  const [promptInputKey, setPromptInputKey] = useState(0)
  const [trustedHostAcknowledged, setTrustedHostAcknowledged] = useState(false)
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [paletteQuery, setPaletteQuery] = useState("")
  const [paletteIndex, setPaletteIndex] = useState(0)
  const [lastRun, setLastRun] = useState<PaletteAction | null>(null)
  const paletteOpenRef = useRef(false)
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
      return "F6 acknowledgement required"
    }
    if (
      profileState.status !== "ready" ||
      profileState.profiles[selectedProfileIndex] === undefined
    ) {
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

  const submitSession = (value: string) => {
    if (paletteOpenRef.current || sessionAction !== null) {
      return
    }
    if (!trustedHostAcknowledged) {
      setSessionMessage("Trusted-host acknowledgement required. Press F6 before launching.")
      return
    }
    if (onSessionLaunch === undefined) {
      setSessionMessage("Session launch is not available in this shell.")
      return
    }
    const selectedProfile =
      profileState.status === "ready" ? profileState.profiles[selectedProfileIndex] : undefined
    if (selectedProfile === undefined) {
      setSessionMessage("Connect an agent profile before launching a session.")
      return
    }
    if (value.trim().length === 0) {
      setSessionMessage("Describe what you wanna build before launching.")
      return
    }

    setSessionAction("launch")
    setSessionMessage(null)
    void onSessionLaunch({
      profileId: selectedProfile.id,
      repository: sessionRepository,
      prompt: value,
      trustedHostConfirmation: true,
    })
      .then((result) => {
        if (result.status === "ready") {
          updateSession(result.session, true)
          setSessionMessage(`Session ${result.session.state}; isolation: ${result.session.isolationMode}.`)
          setPrompt("")
          setPromptInputKey((current) => current + 1)
        } else {
          setSessionMessage(result.reason)
          if (result.session !== undefined) {
            updateSession(result.session)
          }
        }
      })
      .catch(() => {
        setSessionMessage("The local session launch failed.")
      })
      .finally(() => {
        setSessionAction(null)
      })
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

  const toggleAcknowledgement = () => {
    setTrustedHostAcknowledged((current) => !current)
    setSessionMessage(null)
  }

  const handleSessionKeyDown = (name: string) => {
    const nextView = VIEW_KEYS[name]
    if (nextView !== undefined) {
      setView(nextView)
      setProfileActionMessage(null)
      return
    }
    if (name === "f6") {
      toggleAcknowledgement()
    } else if (name === "f7") {
      cancelSelectedSession()
    }
  }

  const paletteEntries: PaletteEntry[] = (() => {
    const readyProfiles =
      profileState.status === "ready"
        ? profileState.profiles.filter((profile) => isReadyProfile(profile.readiness))
        : []
    const selectedProfile =
      profileState.status === "ready"
        ? profileState.profiles[selectedProfileIndex]
        : undefined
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
        subtitle: "switch launch target in the sidebar",
        available: readyProfiles.length > 1,
        reason: readyProfiles.length === 0 ? "no ready profile" : "only one ready profile",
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
    if (entry.action === "profile-select") {
      const readyProfiles =
        profileState.status === "ready"
          ? profileState.profiles.filter((profile) => isReadyProfile(profile.readiness))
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
          setSelectedProfileIndex(profileState.profiles.indexOf(target))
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
      const entry = filtered[Math.min(paletteIndex, filtered.length - 1)]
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
    const nextView = VIEW_KEYS[event.name]
    if (nextView !== undefined) {
      setView(nextView)
      setProfileActionMessage(null)
      return
    }
    if (event.name === "/") {
      openPalette()
      return
    }
    if (view === "Session") {
      // The prompt input owns F-keys on the home view; skip to avoid double-handling.
      return
    }
    if (
      view === "Overview" ||
      view === "Approvals" ||
      view === "Extensions"
    ) {
      if (event.name === "f6") {
        toggleAcknowledgement()
      } else if (event.name === "f7") {
        cancelSelectedSession()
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
      if (event.name === "f7") {
        cancelSelectedSession()
      }
      return
    }
    if (
      view !== "Profiles" ||
      profileState.status !== "ready" ||
      profileState.profiles.length === 0 ||
      profileAction !== null ||
      onProfileAction === undefined
    ) {
      return
    }

    if (event.name === "up" || event.name === "down") {
      const direction = event.name === "up" ? -1 : 1
      setSelectedProfileIndex((current) =>
        (current + direction + profileState.profiles.length) % profileState.profiles.length,
      )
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
        width="23%"
        flexDirection="column"
        border
        borderColor={COLORS.border}
        title="Odessus"
        titleColor={COLORS.secondary}
      />
      <box
        flexGrow={1}
        flexDirection="column"
        border
        borderColor={COLORS.border}
        title={view}
        titleAlignment="center"
        titleColor={COLORS.secondary}
        paddingX={1}
        paddingTop={1}
      >
        <box flexGrow={1} flexDirection="column">
          <Workspace
            state={controlPlane}
            view={view}
            profiles={profileState}
            sessions={sessionState}
            stats={statsState}
            selectedSessionIndex={selectedSessionIndex}
            sessionOutput={sessionOutput}
            profileAction={profileAction}
            profileActionMessage={profileActionMessage}
            selectedProfileIndex={selectedProfileIndex}
            trustedHostAcknowledged={trustedHostAcknowledged}
            sessionAction={sessionAction}
            sessionMessage={sessionMessage}
            onSelectSession={setSelectedSessionIndex}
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
          <box height={3} border borderColor={COLORS.input} justifyContent="center">
            <input
              key={promptInputKey}
              width="100%"
              placeholder="Describe what you wanna build!"
              value={prompt}
              onInput={(value) => {
                if (!paletteOpenRef.current) {
                  setPrompt(value)
                }
              }}
              // OpenTUI's intrinsic `input` type intersects its string callback with DOM's submit event.
              onSubmit={submitSession as never}
              onKeyDown={(event) => handleSessionKeyDown(event.name)}
              focused
            />
          </box>
        ) : null}
        <box height={2} flexDirection="column">
          <text fg={COLORS.muted}>
            {controlPlane.status === "ready" ? `${controlPlane.activeSessions} Active Agents` : "— Active Agents"}
          </text>
          <text fg={COLORS.muted}>
            Out {formatTokenCount(statsState.status === "ready" ? statsState.stats.tokens.out : null)} · In {formatTokenCount(statsState.status === "ready" ? statsState.stats.tokens.in : null)}
          </text>
        </box>
      </box>
      <AgentsSidebar
        profiles={profileState}
        sessions={sessionState}
        selectedProfileIndex={selectedProfileIndex}
        onSelectProfile={setSelectedProfileIndex}
      />
    </box>
  )
}