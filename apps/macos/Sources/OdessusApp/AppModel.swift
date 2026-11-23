import Foundation
import Observation
import OdessusKit
import SwiftUI

/// UI state over the control-plane adapter. It holds no policy: every decision,
/// label and number comes from the Python control plane.
@MainActor
@Observable
final class AppModel {
    enum Connection: Equatable {
        case connecting
        case connected
        case failed(String)
    }

    private(set) var connection: Connection = .connecting
    private(set) var overview: Overview?
    private(set) var sessions: SessionsDocument?
    private(set) var approvals: ApprovalsDocument?
    private(set) var lastUpdated: Date?
    private(set) var outputs: [String: SessionOutput] = [:]
    private(set) var evidence: [String: SessionEvidence] = [:]
    /// Sessions open as tabs in the centre pane, in opening order.
    private(set) var openTabs: [String] = []
    var showsInspector = true
    var showsSidebar = true

    // Operator actions (see AppModel+Actions.swift).
    var profiles: ProfilesDocument?
    var routerModels: RouterModels?
    /// Lasts until the app quits, like the TUI's `/trust`; never persisted.
    var trustedHostAcknowledged = false
    var sheet: ActiveSheet?
    /// Sheets raised from the Settings window present there, not in the main window.
    var settingsSheet: ActiveSheet?
    var pendingLaunch: LaunchRequest?
    var isLaunching = false
    var inFlight: Set<String> = []
    var toasts: [Toast] = []

    /// Draft for the new-session page; survives navigating away.
    var draft = SessionDraft()
    /// Prompts launched from this app run. The control plane stores only a
    /// digest, so older sessions honestly show no prompt.
    var launchedPrompts: [String: String] = [:]
    /// Terminal sessions launched in this app run (evidence covers older ones).
    var terminalSessions: Set<String> = []
    /// Agents in each terminal session, polled for the selected one.
    var panes: [String: [AgentPane]] = [:]
    var focusedPane: [String: String] = [:]
    /// Where each agent may run right now, keyed by profile id.
    var isolationOptions: [String: [IsolationOption]] = [:]
    var runtime: ContainerRuntimeInfo?
    var pendingAgent: (sessionId: String, profileId: String)?
    var pendingPipeline: (repository: String, stages: [PipelineStageSpec], objective: String, customNeeds: CustomPolicyNeedsRequest?)?
    private var pollCount = 0
    private var pullingOutput: Set<String> = []

    /// User-selected appearance (Night Dark default, plus Ghost Light / Auto), synced to window & SwiftTerm.
    var appearanceMode: AppearanceMode = AppearanceMode(
        rawValue: UserDefaults.standard.string(forKey: "appearanceMode") ?? "dark"
    ) ?? .dark {
        didSet {
            UserDefaults.standard.set(appearanceMode.rawValue, forKey: "appearanceMode")
        }
    }

    var sessionViewMode: [String: SessionViewMode] = [:]
    var showsTerminalDrawer = false

    func effectiveViewMode(for session: ManagedSession) -> SessionViewMode {
        if let explicit = sessionViewMode[session.id] { return explicit }
        return isTerminal(session.id) ? .terminals : .chat
    }

    var sidebarSearch = ""
    var pinnedSessionIds: Set<String> = Set(
        UserDefaults.standard.stringArray(forKey: "pinnedSessionIds") ?? []
    ) {
        didSet {
            UserDefaults.standard.set(Array(pinnedSessionIds), forKey: "pinnedSessionIds")
        }
    }

    /// Unified session memory per session id (Merkle root, stages, error provenance).
    var sessionMemories: [String: SessionMemoryDocument] = [:]
    /// Operator-closed terminal panes (keeps history + harnessSessionId accessible).
    var closedTerminalPanes: [String: Set<String>] = [:]
    /// Explicitly opened transcript replay for a closed pane.
    var replayingPane: [String: String] = [:]
    /// Advisory prompt policy preview from `policy_evaluate`.
    var policyPreview: PolicyPreviewDocument?

    var navBackStack: [Selection] = []
    var navForwardStack: [Selection] = []
    private var isNavigatingHistory = false

    var selection: Selection = .newSession {
        didSet {
            guard selection != oldValue else { return }
            if !isNavigatingHistory {
                navBackStack.append(oldValue)
                if navBackStack.count > 40 { navBackStack.removeFirst() }
                navForwardStack.removeAll()
            }
            if case .session(let id) = selection, !openTabs.contains(id) { openTabs.append(id) }
            followSelectedOutput()
            Task {
                await refreshEvidence()
                await refreshSessionMemory()
            }
        }
    }

    func performHistoryJump(to target: Selection) {
        isNavigatingHistory = true
        defer { isNavigatingHistory = false }
        selection = target
    }

    func closeTab(_ id: String) {
        guard let index = openTabs.firstIndex(of: id) else { return }
        openTabs.remove(at: index)
        if selection == .session(id) {
            selection = openTabs.isEmpty ? .newSession : .session(openTabs[min(index, openTabs.count - 1)])
        }
    }

    func removeCachedSession(_ id: String) {
        closeTab(id)
        if selection == .session(id) {
            selection = .newSession
        }
        outputs.removeValue(forKey: id)
        evidence.removeValue(forKey: id)
        panes.removeValue(forKey: id)
        focusedPane.removeValue(forKey: id)
        sessionMemories.removeValue(forKey: id)
        launchedPrompts.removeValue(forKey: id)
        terminalSessions.remove(id)
        sessionViewMode.removeValue(forKey: id)
        closedTerminalPanes.removeValue(forKey: id)
        replayingPane.removeValue(forKey: id)
        pinnedSessionIds.remove(id)
        var titles = (UserDefaults.standard.dictionary(forKey: "sessionTitles") as? [String: String]) ?? [:]
        if titles.removeValue(forKey: id) != nil {
            UserDefaults.standard.set(titles, forKey: "sessionTitles")
        }
    }

    func session(_ id: String) -> ManagedSession? {
        sessions?.sessions?.first { $0.id == id }
    }

    private func refreshEvidence() async {
        guard let client, case .session(let id) = selection else { return }
        if let loaded = try? await client.sessionEvidence(sessionId: id) { evidence[id] = loaded }
    }

    /// Loads evidence, unified Merkle memory, panes, and output for any session ID
    /// (used when viewing Agent Screen from the sidebar hub outside `.session(id)`).
    func loadSessionSnapshot(for id: String) async {
        guard let client else { return }
        if let loaded = try? await client.sessionEvidence(sessionId: id) {
            evidence[id] = loaded
        }
        if let response = try? await client.sessionMemory(sessionId: id),
           response.isReady,
           let memory = response.memory,
           sessionMemories[id] != memory {
            withAnimation(Motion.fade) { sessionMemories[id] = memory }
        }
        if let document = try? await client.sessionPanes(sessionId: id),
           let list = document.panes,
           panes[id] != list {
            withAnimation(Motion.snappy) { panes[id] = list }
        }
        _ = await pullOutput(for: id)
    }

    private(set) var client: AdapterClient?
    private var poller: Task<Void, Never>?
    private var outputPoller: Task<Void, Never>?
    private let pollInterval: Duration = .seconds(3)

    func connect() async {
        await disconnect()
        connection = .connecting

        let bundled = Bundle.main.object(forInfoDictionaryKey: "OdessusRepositoryPath") as? String
        guard let launch = LaunchResolver.resolve(
            environment: ProcessInfo.processInfo.environment,
            bundledRepositoryPath: bundled,
            home: FileManager.default.homeDirectoryForCurrentUser,
            isExecutable: { FileManager.default.isExecutableFile(atPath: $0) }
        ) else {
            connection = .failed(
                "Could not find the Odessus control plane. Set ODESSUS_REPO to your checkout or ODESSUS_TUI_ADAPTER to the odessus executable."
            )
            return
        }

        let client = AdapterClient(transport: ProcessTransport(launch: launch))
        do {
            try await client.start()
        } catch {
            connection = .failed(error.localizedDescription)
            return
        }
        self.client = client
        connection = .connected
        await refresh()
        followSelectedOutput()
        Task { await loadProfiles() }
        poller = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: self?.pollInterval ?? .seconds(3))
                guard !Task.isCancelled else { return }
                await self?.refresh()
            }
        }
    }

    func refresh() async {
        guard let client else { return }
        do {
            async let overview = client.overview()
            async let sessions = client.sessions()
            async let approvals = client.approvals()
            let (o, s, a) = try await (overview, sessions, approvals)
            self.overview = o
            self.sessions = s
            self.approvals = a
            lastUpdated = Date()
            await refreshEvidence()
            await refreshSessionMemory()
            await refreshPanes()
            pollCount += 1
            if runtime == nil || pollCount % 5 == 0 {
                runtime = try? await client.containerRuntime()
            }
            if connection != .connected { connection = .connected }
        } catch {
            // Stop polling a dead adapter; the UI offers an explicit Retry.
            poller?.cancel()
            poller = nil
            connection = .failed(error.localizedDescription)
        }
    }

    var selectedSession: ManagedSession? {
        guard case .session(let id) = selection else { return nil }
        return sessions?.sessions?.first { $0.id == id }
    }

    /// Sessions grouped by repository, like threads under a project.
    var projects: [Project] {
        let all = sessions?.sessions ?? []
        var order: [String] = []
        var grouped: [String: [ManagedSession]] = [:]
        for session in all {
            if grouped[session.repository] == nil { order.append(session.repository) }
            grouped[session.repository, default: []].append(session)
        }
        return order.map { Project(repository: $0, sessions: grouped[$0] ?? []) }
    }

    // MARK: - Output

    /// Polls the selected session's output until the adapter says it is complete.
    func followSelectedOutput() {
        outputPoller?.cancel()
        outputPoller = nil
        guard case .session(let id) = selection, client != nil else { return }
        if isTerminal(id) && sessionViewMode[id] != .chat {
            return
        }
        outputPoller = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                let finished = await self.pullOutput(for: id)
                if finished { return }
                try? await Task.sleep(for: .seconds(1))
            }
        }
    }

    /// Returns true when there is nothing more to follow.
    private func pullOutput(for id: String) async -> Bool {
        guard let client else { return true }
        if pullingOutput.contains(id) { return false }
        let existing = outputs[id] ?? SessionOutput()
        if existing.complete { return true }
        let startCursor = existing.cursor
        pullingOutput.insert(id)
        defer { pullingOutput.remove(id) }
        do {
            let page = try await client.readSessionOutput(sessionId: id, cursor: startCursor)
            guard !Task.isCancelled else { return true }
            var output = outputs[id] ?? SessionOutput()
            if output.cursor != startCursor {
                return output.complete
            }
            guard page.isReady, let cursor = page.cursor else {
                output.reason = page.reason ?? "Output is unavailable."
                outputs[id] = output
                return page.status == "blocked"
            }
            output.reason = nil
            output.append(page.stdout ?? "", stream: .stdout)
            output.append(page.stderr ?? "", stream: .stderr)
            output.cursor = cursor
            output.complete = page.complete ?? false
            if output.complete { output.stream.finish() }
            output.truncated = output.truncated || (page.outputTruncated ?? false)
            outputs[id] = output
            return output.complete
        } catch {
            var output = outputs[id] ?? SessionOutput()
            output.reason = error.localizedDescription
            outputs[id] = output
            return false
        }
    }

    func disconnect() async {
        poller?.cancel()
        poller = nil
        outputPoller?.cancel()
        outputPoller = nil
        let client = self.client
        self.client = nil
        await client?.close()
    }
}

struct SessionDraft: Equatable {
    var repository: String?
    var profileId: String?
    var prompt = ""
    /// Headless streaming Chat UI (default) or the agent's own interactive terminal.
    var terminal = false
    /// "trusted_host", "docker", or "docker_sandbox".
    var isolation = "trusted_host"
    var preset = "auto_route"
    var sbxMode = "direct_mount"
    var customAllowHosts: [String] = []
    /// Ordered harness profile ids for consecutive multi-harness pipelines.
    var pipelineProfileIds: [String] = []
}

enum SessionViewMode: String, CaseIterable, Identifiable, Sendable {
    case chat = "Chat"
    case agentScreen = "Agent Screen"
    case terminals = "Terminals"

    var id: String { rawValue }
}

enum Selection: Hashable {
    case newSession
    case agentScreen
    case overview
    case approvals
    case session(String)
}

struct Project: Identifiable {
    let repository: String
    let sessions: [ManagedSession]

    var id: String { repository }
    var name: String {
        let last = URL(fileURLWithPath: repository).lastPathComponent
        return last.isEmpty ? repository : last
    }
}

/// Captured output, kept in arrival order and bounded so a chatty agent
/// cannot grow the app without limit.
struct SessionOutput: Equatable {
    enum Stream: Equatable { case stdout, stderr }

    struct Chunk: Identifiable, Equatable {
        let id: Int
        let stream: Stream
        var text: String
    }

    static let maxCharacters = 400_000

    var chunks: [Chunk] = []
    /// Parsed view of stdout (agent JSON lines, or raw text).
    var stream = AgentStreamParser()
    var cursor: OutputCursor = .start
    var complete = false
    var truncated = false
    var droppedLocally = false
    var reason: String?
    private var nextId = 0
    private var characters = 0

    var isEmpty: Bool { chunks.isEmpty }
    var stderrText: String { chunks.filter { $0.stream == .stderr }.map(\.text).joined() }

    mutating func append(_ text: String, stream kind: Stream) {
        guard !text.isEmpty else { return }
        if kind == .stdout { stream.feed(text) }
        let stream = kind
        characters += text.count
        if let last = chunks.indices.last, chunks[last].stream == stream {
            chunks[last].text += text
        } else {
            chunks.append(Chunk(id: nextId, stream: stream, text: text))
            nextId += 1
        }
        while characters > Self.maxCharacters, let first = chunks.first {
            let excess = characters - Self.maxCharacters
            if first.text.count <= excess {
                characters -= first.text.count
                chunks.removeFirst()
            } else {
                chunks[0].text.removeFirst(excess)
                characters -= excess
            }
            droppedLocally = true
        }
    }
}
