import type { ControlPlaneState } from "./app"

const PROTOCOL_VERSION = 1
const REQUEST_IDS = {
  overview: "startup",
  profiles: "profiles",
  sessions: "sessions",
  stats: "stats",
} as const
const REQUEST_TIMEOUT_MS = 5_000

type AdapterMethod = "overview" | "profiles" | "sessions" | "stats" | "profile_probe" | "profile_connect" | "session_launch" | "session_cancel" | "read_session_output"
type RecordValue = Record<string, unknown>
type AdapterResult =
  | { ok: true; result: RecordValue }
  | { ok: false; reason: string }

type PendingRequest = {
  resolve: (response: unknown | undefined) => void
  timeout: ReturnType<typeof setTimeout>
}

export type ProfileReadiness =
  | "detected"
  | "executable_ready"
  | "connected"
  | "unavailable"

export type HostBackendMode =
  | "firecracker"
  | "apple_virtualization"
  | "hyperv"
  | "wsl2"
  | "docker"

export interface HostBackendReadiness {
  mode: HostBackendMode | null
  hostSystem: string
  architecture: string
  ready: boolean | null
  issues: string[]
}

export interface DiscoveredProfile {
  id: string
  name: string
  executable: string
  readiness: ProfileReadiness
}

export type ProfilesState =
  | { status: "ready"; profiles: DiscoveredProfile[] }
  | { status: "unavailable"; reason: string }

export type ManagedSessionState =
  | "queued"
  | "running"
  | "approval_pending"
  | "completed"
  | "failed"
  | "cancelled"
  | "expired"

export interface SessionOutputCursor {
  stdout: number
  stderr: number
}

export interface SessionOutputPage {
  sessionId: string
  stdout: string
  stderr: string
  cursor: SessionOutputCursor
  complete: boolean
  outputTruncated: boolean
}

export type SessionOutputState =
  | { status: "loading" }
  | { status: "ready"; page: SessionOutputPage }
  | { status: "blocked" | "unavailable"; reason: string }

export interface ManagedSession {
  id: string
  profileId: string
  repository: string
  promptDigest: string
  executionMode: "trusted_host"
  isolationMode: "trusted_host"
  state: ManagedSessionState
  processId: number | null
  evidenceDirectory: string
}

export type SessionsState =
  | { status: "ready"; sessions: ManagedSession[] }
  | { status: "unavailable"; reason: string }

export interface TuiStats {
  activeSessions: number
  maxSessions: number
  pendingApprovals: number
  sessions: Record<string, number>
  mcpServers: Record<string, number>
  tokens: { out: number | null; in: number | null }
  hostBackend: HostBackendReadiness
}

export type StatsState =
  | { status: "ready"; stats: TuiStats }
  | { status: "unavailable"; reason: string }

export interface SessionLaunchRequest {
  profileId: string
  repository: string
  prompt: string
  trustedHostConfirmation: boolean
}

export type SessionMutationResult =
  | { status: "ready"; session: ManagedSession }
  | { status: "blocked" | "unavailable" | "failed"; reason: string; session?: ManagedSession }

export type ProfileAction = "probe" | "connect"

export type ProfileActionResult =
  | { status: "ready"; profile: DiscoveredProfile }
  | { status: "blocked" | "unavailable"; reason: string }

function isRecord(value: unknown): value is RecordValue {
  return typeof value === "object" && value !== null && !Array.isArray(value)
}

function isInteger(value: unknown): value is number {
  return typeof value === "number" && Number.isInteger(value)
}

function isProfileReadiness(value: unknown): value is ProfileReadiness {
  return (
    value === "detected" ||
    value === "executable_ready" ||
    value === "connected" ||
    value === "unavailable"
  )
}

function isHostBackendMode(value: unknown): value is HostBackendMode {
  return (
    value === "firecracker" ||
    value === "apple_virtualization" ||
    value === "hyperv" ||
    value === "wsl2" ||
    value === "docker"
  )
}

function hostBackendFromValue(value: unknown): HostBackendReadiness | undefined {
  if (!isRecord(value)) {
    return undefined
  }
  if (
    (value.mode !== null && !isHostBackendMode(value.mode)) ||
    typeof value.host_system !== "string" ||
    typeof value.architecture !== "string" ||
    (value.ready !== true && value.ready !== false && value.ready !== null) ||
    !Array.isArray(value.issues) ||
    value.issues.some((issue) => typeof issue !== "string")
  ) {
    return undefined
  }
  return {
    mode: value.mode,
    hostSystem: value.host_system,
    architecture: value.architecture,
    ready: value.ready,
    issues: value.issues,
  }
}

function isManagedSessionState(value: unknown): value is ManagedSessionState {
  return (
    value === "queued" ||
    value === "running" ||
    value === "approval_pending" ||
    value === "completed" ||
    value === "failed" ||
    value === "cancelled" ||
    value === "expired"
  )
}

function unavailable(reason: string): ControlPlaneState {
  return { status: "unavailable", reason: reason.slice(0, 300) }
}

function unavailableProfiles(reason: string): ProfilesState {
  return { status: "unavailable", reason: reason.slice(0, 300) }
}

function readResult(response: unknown, requestId: string): AdapterResult {
  if (
    !isRecord(response) ||
    response.version !== PROTOCOL_VERSION ||
    response.id !== requestId
  ) {
    return { ok: false, reason: "The local control plane returned an unsupported response." }
  }
  if (response.ok !== true) {
    const error = isRecord(response.error) ? response.error.message : undefined
    return {
      ok: false,
      reason:
        typeof error === "string"
          ? error
          : "The local control plane rejected the request.",
    }
  }
  if (!isRecord(response.result)) {
    return { ok: false, reason: "The local control plane returned an invalid response." }
  }
  return { ok: true, result: response.result }
}

function sessionFromValue(value: unknown): ManagedSession | undefined {
  if (!isRecord(value)) {
    return undefined
  }
  if (
    typeof value.id !== "string" ||
    typeof value.profile_id !== "string" ||
    typeof value.repository !== "string" ||
    typeof value.prompt_digest !== "string" ||
    !/^[0-9a-f]{64}$/.test(value.prompt_digest) ||
    value.execution_mode !== "trusted_host" ||
    value.isolation_mode !== "trusted_host" ||
    !isManagedSessionState(value.state) ||
    (value.process_id !== null && !isInteger(value.process_id)) ||
    typeof value.evidence_directory !== "string"
  ) {
    return undefined
  }
  return {
    id: value.id,
    profileId: value.profile_id,
    repository: value.repository,
    promptDigest: value.prompt_digest,
    executionMode: "trusted_host",
    isolationMode: "trusted_host",
    state: value.state,
    processId: value.process_id,
    evidenceDirectory: value.evidence_directory,
  }
}

function profileFromValue(value: unknown): DiscoveredProfile | undefined {
  if (!isRecord(value)) {
    return undefined
  }
  if (
    typeof value.id !== "string" ||
    typeof value.name !== "string" ||
    typeof value.executable !== "string" ||
    !isProfileReadiness(value.readiness)
  ) {
    return undefined
  }
  return {
    id: value.id,
    name: value.name,
    executable: value.executable,
    readiness: value.readiness,
  }
}

export function controlPlaneStateFromResponse(response: unknown): ControlPlaneState {
  const parsed = readResult(response, REQUEST_IDS.overview)
  if (!parsed.ok) {
    return unavailable(parsed.reason)
  }
  const result = parsed.result
  if (result.status === "unavailable") {
    return unavailable(
      typeof result.reason === "string"
        ? result.reason
        : "The control plane is unavailable.",
    )
  }
  if (
    result.status !== "ready" ||
    !isInteger(result.active_sessions) ||
    !isInteger(result.max_sessions) ||
    !isInteger(result.pending_approvals)
  ) {
    return unavailable("The local control plane returned an invalid overview.")
  }
  const state = {
    status: "ready" as const,
    activeSessions: result.active_sessions,
    maxSessions: result.max_sessions,
    pendingApprovals: result.pending_approvals,
  }
  if (result.host_backend === undefined) {
    return state
  }
  const hostBackend = hostBackendFromValue(result.host_backend)
  return hostBackend === undefined
    ? unavailable("The local control plane returned invalid backend readiness.")
    : { ...state, hostBackend }
}

export function profilesStateFromResponse(response: unknown): ProfilesState {
  const parsed = readResult(response, REQUEST_IDS.profiles)
  if (!parsed.ok) {
    return unavailableProfiles(parsed.reason)
  }
  const result = parsed.result
  if (result.status === "unavailable") {
    return unavailableProfiles(
      typeof result.reason === "string"
        ? result.reason
        : "Profile discovery is unavailable.",
    )
  }
  if (result.status !== "ready" || !Array.isArray(result.profiles)) {
    return unavailableProfiles("The local control plane returned invalid profiles.")
  }

  const profiles: DiscoveredProfile[] = []
  for (const value of result.profiles) {
    const profile = profileFromValue(value)
    if (profile === undefined) {
      return unavailableProfiles("The local control plane returned invalid profiles.")
    }
    profiles.push(profile)
  }
  return { status: "ready", profiles }
}

export function sessionsStateFromResponse(response: unknown): SessionsState {
  const parsed = readResult(response, REQUEST_IDS.sessions)
  if (!parsed.ok) {
    return { status: "unavailable", reason: parsed.reason.slice(0, 300) }
  }
  const result = parsed.result
  if (result.status === "unavailable") {
    return {
      status: "unavailable",
      reason:
        typeof result.reason === "string"
          ? result.reason.slice(0, 300)
          : "Session listing is unavailable.",
    }
  }
  if (result.status !== "ready" || !Array.isArray(result.sessions)) {
    return { status: "unavailable", reason: "The local control plane returned invalid sessions." }
  }
  const sessions: ManagedSession[] = []
  for (const value of result.sessions) {
    const session = sessionFromValue(value)
    if (session === undefined) {
      return { status: "unavailable", reason: "The local control plane returned invalid sessions." }
    }
    sessions.push(session)
  }
  return { status: "ready", sessions }
}

function recordOfNumbers(value: unknown): Record<string, number> | undefined {
  if (!isRecord(value)) {
    return undefined
  }
  const result: Record<string, number> = {}
  for (const [key, entry] of Object.entries(value)) {
    if (!isInteger(entry) || entry < 0) {
      return undefined
    }
    result[key] = entry
  }
  return result
}

export function statsStateFromResponse(response: unknown): StatsState {
  const parsed = readResult(response, REQUEST_IDS.overview)
  if (!parsed.ok) {
    return { status: "unavailable", reason: parsed.reason.slice(0, 300) }
  }
  const result = parsed.result
  if (result.status === "unavailable") {
    return {
      status: "unavailable",
      reason:
        typeof result.reason === "string"
          ? result.reason.slice(0, 300)
          : "Session stats are unavailable.",
    }
  }
  if (
    result.status !== "ready" ||
    !isInteger(result.active_sessions) ||
    !isInteger(result.max_sessions) ||
    !isInteger(result.pending_approvals) ||
    !isRecord(result.tokens) ||
    (result.tokens.out !== null && !isInteger(result.tokens.out)) ||
    (result.tokens.in !== null && !isInteger(result.tokens.in)) ||
    !isRecord(result.mcp) ||
    !Array.isArray(result.mcp.issues) ||
    result.mcp.issues.some((issue) => typeof issue !== "string")
  ) {
    return { status: "unavailable", reason: "The local control plane returned invalid stats." }
  }
  const sessions = recordOfNumbers(result.sessions)
  const mcpServers = recordOfNumbers(result.mcp.servers)
  const hostBackend = hostBackendFromValue(result.host_backend)
  if (sessions === undefined || mcpServers === undefined || hostBackend === undefined) {
    return { status: "unavailable", reason: "The local control plane returned invalid stats." }
  }
  return {
    status: "ready",
    stats: {
      activeSessions: result.active_sessions,
      maxSessions: result.max_sessions,
      pendingApprovals: result.pending_approvals,
      sessions,
      mcpServers,
      hostBackend,
      tokens: {
        out: result.tokens.out,
        in: result.tokens.in,
      },
    },
  }
}

export function sessionMutationStateFromResponse(
  response: unknown,
  requestId: string,
): SessionMutationResult {
  const parsed = readResult(response, requestId)
  if (!parsed.ok) {
    return { status: "unavailable", reason: parsed.reason.slice(0, 300) }
  }
  const result = parsed.result
  if (
    result.status === "blocked" ||
    result.status === "unavailable" ||
    result.status === "failed"
  ) {
    return {
      status: result.status,
      reason:
        typeof result.reason === "string"
          ? result.reason.slice(0, 300)
          : "The session action was not completed.",
      session: sessionFromValue(result.session),
    }
  }
  const session = sessionFromValue(result.session)
  if (
    (result.status !== "running" && result.status !== "ready") ||
    session === undefined
  ) {
    return { status: "unavailable", reason: "The local control plane returned an invalid session." }
  }
  return { status: "ready", session }
}

export function sessionOutputStateFromResponse(
  response: unknown,
  requestId: string,
): SessionOutputState {
  const parsed = readResult(response, requestId)
  if (!parsed.ok) {
    return { status: "unavailable", reason: parsed.reason }
  }
  const result = parsed.result
  if (result.status === "blocked" || result.status === "unavailable") {
    return {
      status: result.status,
      reason:
        typeof result.reason === "string"
          ? result.reason.slice(0, 300)
          : "The session output request was not completed.",
    }
  }
  if (
    result.status !== "ready" ||
    typeof result.session_id !== "string" ||
    typeof result.stdout !== "string" ||
    typeof result.stderr !== "string" ||
    !isRecord(result.cursor) ||
    !isInteger(result.cursor.stdout) ||
    result.cursor.stdout < 0 ||
    !isInteger(result.cursor.stderr) ||
    result.cursor.stderr < 0 ||
    typeof result.complete !== "boolean" ||
    typeof result.output_truncated !== "boolean"
  ) {
    return {
      status: "unavailable",
      reason: "The local control plane returned invalid session output.",
    }
  }
  return {
    status: "ready",
    page: {
      sessionId: result.session_id,
      stdout: result.stdout,
      stderr: result.stderr,
      cursor: {
        stdout: result.cursor.stdout,
        stderr: result.cursor.stderr,
      },
      complete: result.complete,
      outputTruncated: result.output_truncated,
    },
  }
}

export function profileActionStateFromResponse(
  response: unknown,
  requestId: string,
): ProfileActionResult {
  const parsed = readResult(response, requestId)
  if (!parsed.ok) {
    return { status: "unavailable", reason: parsed.reason }
  }
  const result = parsed.result
  if (result.status === "blocked" || result.status === "unavailable") {
    return {
      status: result.status,
      reason:
        typeof result.reason === "string"
          ? result.reason
          : "The profile action was not completed.",
    }
  }
  const profile = profileFromValue(result.profile)
  if (result.status !== "ready" || profile === undefined) {
    return { status: "unavailable", reason: "The local control plane returned an invalid profile." }
  }
  return { status: "ready", profile }
}

export class AdapterClient {
  private process: Bun.Subprocess<"pipe", "pipe", "inherit"> | undefined
  private requestSequence = 0
  private pending = new Map<string, PendingRequest>()

  nextRequestId(prefix: string): string {
    return `${prefix}-${++this.requestSequence}`
  }

  async request(
    method: AdapterMethod,
    id: string,
    params: Record<string, unknown> = {},
  ): Promise<unknown | undefined> {
    const process = await this.ensureProcess()
    if (process === undefined || typeof process.stdin === "number" || process.stdin == null) {
      return undefined
    }
    return new Promise((resolve) => {
      const timeout = setTimeout(() => {
        this.pending.delete(id)
        resolve(undefined)
      }, REQUEST_TIMEOUT_MS)
      this.pending.set(id, { resolve, timeout })
      try {
        process.stdin.write(
          `${JSON.stringify({ version: PROTOCOL_VERSION, id, method, params })}\n`,
        )
        process.stdin.flush()
      } catch {
        clearTimeout(timeout)
        this.pending.delete(id)
        resolve(undefined)
      }
    })
  }

  async close(): Promise<void> {
    const process = this.process
    if (process === undefined) {
      return
    }
    try {
      if (typeof process.stdin !== "number" && process.stdin != null) {
        process.stdin.end()
      }
      await process.exited
    } catch {
      process.kill()
    }
    this.process = undefined
  }

  private async ensureProcess(): Promise<Bun.Subprocess<"pipe", "pipe", "inherit"> | undefined> {
    if (this.process !== undefined && this.process.exitCode === null) {
      return this.process
    }
    try {
      const process = Bun.spawn(
        [Bun.env.ODESSUS_TUI_ADAPTER ?? "odessus", "tui-adapter"],
        {
          stdin: "pipe",
          stdout: "pipe",
          stderr: "inherit",
        },
      )
      this.process = process
      void this.readLoop(process, process.stdout.getReader())
      return process
    } catch {
      return undefined
    }
  }

  private async readLoop(
    process: Bun.Subprocess<"pipe", "pipe", "inherit">,
    reader: ReadableStreamDefaultReader<Uint8Array>,
  ): Promise<void> {
    const decoder = new TextDecoder()
    let buffer = ""
    try {
      while (true) {
        const chunk = await reader.read()
        buffer += decoder.decode(chunk.value, { stream: !chunk.done })
        let newline = buffer.indexOf("\n")
        while (newline >= 0) {
          const line = buffer.slice(0, newline).replace(/\r$/, "")
          buffer = buffer.slice(newline + 1)
          if (line) {
            try {
              const response: unknown = JSON.parse(line)
              if (isRecord(response) && typeof response.id === "string") {
                const pending = this.pending.get(response.id)
                if (pending !== undefined) {
                  clearTimeout(pending.timeout)
                  this.pending.delete(response.id)
                  pending.resolve(response)
                }
              }
            } catch {
              // Ignore malformed unsolicited lines; the matching request times out.
            }
          }
          newline = buffer.indexOf("\n")
        }
        if (chunk.done) {
          break
        }
      }
    } catch {
      // Resolve pending requests below as unavailable.
    } finally {
      for (const pending of this.pending.values()) {
        clearTimeout(pending.timeout)
        pending.resolve(undefined)
      }
      this.pending.clear()
      if (this.process === process) {
        this.process = undefined
      }
    }
  }
}

export async function loadControlPlaneState(
  client: AdapterClient,
): Promise<ControlPlaneState> {
  const response = await client.request("overview", REQUEST_IDS.overview)
  return response === undefined
    ? unavailable("The local control-plane adapter could not be started.")
    : controlPlaneStateFromResponse(response)
}

export async function loadProfilesState(client: AdapterClient): Promise<ProfilesState> {
  const response = await client.request("profiles", REQUEST_IDS.profiles)
  return response === undefined
    ? unavailableProfiles("The local profile discovery adapter could not be started.")
    : profilesStateFromResponse(response)
}

export async function loadSessionsState(client: AdapterClient): Promise<SessionsState> {
  const response = await client.request("sessions", REQUEST_IDS.sessions)
  return response === undefined
    ? { status: "unavailable", reason: "The local session adapter could not be started." }
    : sessionsStateFromResponse(response)
}

export async function loadStats(client: AdapterClient): Promise<StatsState> {
  const response = await client.request("stats", REQUEST_IDS.stats)
  return response === undefined
    ? { status: "unavailable", reason: "The local stats adapter could not be started." }
    : statsStateFromResponse(response)
}

export async function runProfileAction(
  client: AdapterClient,
  profileId: string,
  action: ProfileAction,
): Promise<ProfileActionResult> {
  const method: AdapterMethod = action === "probe" ? "profile_probe" : "profile_connect"
  const requestId = client.nextRequestId(`profile-action-${action}-${profileId}`)
  const params: Record<string, unknown> = { profile_id: profileId }
  if (action === "connect") {
    params.operator_confirmation = true
  }
  const response = await client.request(method, requestId, params)
  return response === undefined
    ? { status: "unavailable", reason: "The local profile adapter could not be started." }
    : profileActionStateFromResponse(response, requestId)
}

export async function launchSession(
  client: AdapterClient,
  request: SessionLaunchRequest,
): Promise<SessionMutationResult> {
  const requestId = client.nextRequestId("session-launch")
  const response = await client.request("session_launch", requestId, {
    profile_id: request.profileId,
    repository: request.repository,
    prompt: request.prompt,
    trusted_host_confirmation: request.trustedHostConfirmation,
  })
  return response === undefined
    ? { status: "unavailable", reason: "The local session adapter could not be started." }
    : sessionMutationStateFromResponse(response, requestId)
}

export async function readSessionOutput(
  client: AdapterClient,
  sessionId: string,
  cursor: SessionOutputCursor,
): Promise<SessionOutputState> {
  const requestId = client.nextRequestId(`session-output-${sessionId}`)
  const response = await client.request("read_session_output", requestId, {
    session_id: sessionId,
    cursor,
  })
  return response === undefined
    ? { status: "unavailable", reason: "The local session adapter could not be started." }
    : sessionOutputStateFromResponse(response, requestId)
}

export async function cancelSession(
  client: AdapterClient,
  sessionId: string,
  reason: string,
): Promise<SessionMutationResult> {
  const requestId = client.nextRequestId(`session-cancel-${sessionId}`)
  const response = await client.request("session_cancel", requestId, {
    session_id: sessionId,
    reason,
  })
  return response === undefined
    ? { status: "unavailable", reason: "The local session adapter could not be started." }
    : sessionMutationStateFromResponse(response, requestId)
}
