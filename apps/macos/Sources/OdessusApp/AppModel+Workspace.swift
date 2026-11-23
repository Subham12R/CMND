import AppKit
import Foundation
import OdessusKit
import SwiftUI

// Multiple agents per session, isolation choices, titles, navigation, and session memory.
extension AppModel {
    // MARK: Navigation & Pinning

    var canGoBack: Bool { !navBackStack.isEmpty }
    var canGoForward: Bool { !navForwardStack.isEmpty }

    func navigateBack() {
        guard let previous = navBackStack.popLast() else { return }
        navForwardStack.append(selection)
        withAnimation(Motion.snappy) { performHistoryJump(to: previous) }
    }

    func navigateForward() {
        guard let next = navForwardStack.popLast() else { return }
        navBackStack.append(selection)
        withAnimation(Motion.snappy) { performHistoryJump(to: next) }
    }

    func isPinned(_ sessionId: String) -> Bool {
        pinnedSessionIds.contains(sessionId)
    }

    func togglePin(_ sessionId: String) {
        withAnimation(Motion.snappy) {
            if pinnedSessionIds.contains(sessionId) {
                pinnedSessionIds.remove(sessionId)
            } else {
                pinnedSessionIds.insert(sessionId)
            }
        }
    }

    var pinnedSessions: [ManagedSession] {
        let query = sidebarSearch.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let all = (sessions?.sessions ?? []).filter { pinnedSessionIds.contains($0.id) }
        guard !query.isEmpty else { return all }
        return all.filter { matchesSearch($0, query: query) }
    }

    var filteredProjects: [Project] {
        let query = sidebarSearch.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !query.isEmpty else { return projects }
        return projects.compactMap { project in
            if project.name.lowercased().contains(query) || project.repository.lowercased().contains(query) {
                return project
            }
            let matching = project.sessions.filter { matchesSearch($0, query: query) }
            return matching.isEmpty ? nil : Project(repository: project.repository, sessions: matching)
        }
    }

    private func matchesSearch(_ session: ManagedSession, query: String) -> Bool {
        title(for: session).lowercased().contains(query)
            || session.shortId.lowercased().contains(query)
            || (profile(session.profileId)?.name.lowercased().contains(query) ?? false)
            || (sessionMemories[session.id]?.objective.lowercased().contains(query) ?? false)
    }

    // MARK: Unified Memory & Panes

    func refreshSessionMemory() async {
        guard let client, case .session(let id) = selection else { return }
        if let response = try? await client.sessionMemory(sessionId: id),
           response.isReady,
           let memory = response.memory {
            if sessionMemories[id] != memory {
                withAnimation(Motion.fade) { sessionMemories[id] = memory }
            }
        }
    }

    func refreshPanes() async {
        guard let client, case .session(let id) = selection else { return }
        guard isTerminal(id) || !(panes[id]?.isEmpty ?? true) || sessionMemories[id] != nil else { return }
        if let document = try? await client.sessionPanes(sessionId: id), let list = document.panes {
            if panes[id] != list { withAnimation(Motion.snappy) { panes[id] = list } }
        }
    }

    /// Closes a terminal pane in UI and notifies control plane (keeping stage history + harnessSessionId).
    func closeTerminalPane(sessionId: String, pane: String) async {
        withAnimation(Motion.snappy) {
            closedTerminalPanes[sessionId, default: []].insert(pane)
            if replayingPane[sessionId] == pane {
                replayingPane[sessionId] = nil
            }
            let closed = closedTerminalPanes[sessionId] ?? []
            let remaining = (panes[sessionId] ?? []).filter { !closed.contains($0.pane) && $0.closed != true && $0.status != "queued" }
            if focusedPane[sessionId] == pane {
                focusedPane[sessionId] = remaining.first?.pane
            }
        }
        guard let client, session(sessionId)?.isActive == true else { return }
        _ = try? await client.closeStage(sessionId: sessionId, pane: pane)
        await refreshPanes()
        await refreshSessionMemory()
    }

    func openReplayPane(sessionId: String, pane: String) {
        withAnimation(Motion.snappy) {
            if replayingPane[sessionId] == pane {
                replayingPane[sessionId] = nil
            } else {
                closedTerminalPanes[sessionId]?.remove(pane)
                replayingPane[sessionId] = pane
                focusedPane[sessionId] = pane
            }
        }
    }

    /// Starts another agent in the same working copy. Needs the trusted-host
    /// acknowledgement exactly like a launch.
    func addAgent(sessionId: String, profileId: String) async {
        guard let result = await performAction("add-agent", { [trustedHostAcknowledged] client in
            try await client.addAgent(sessionId: sessionId, profileId: profileId,
                                      trustedHostConfirmed: trustedHostAcknowledged)
        }) else { return }
        if result.needsTrustedHostAcknowledgement {
            pendingAgent = (sessionId, profileId)
            pendingLaunch = nil
            sheet = .trust
            return
        }
        guard result.status == "running", let pane = result.pane else {
            notify(.failure, "Agent didn't start", detail: result.reason)
            return
        }
        pendingAgent = nil
        replayingPane[sessionId] = nil
        closedTerminalPanes[sessionId]?.remove(pane)
        focusedPane[sessionId] = pane
        await refreshPanes()
        await refreshSessionMemory()
        notify(.success, "\(profile(profileId).map(label(for:)) ?? "Agent") joined the session")
    }

    func closeAgent(sessionId: String, pane: String) async {
        guard let result = await performAction("close-\(sessionId)-\(pane)", { client in
            try await client.closeAgent(sessionId: sessionId, pane: pane)
        }) else { return }
        if result.status != "ready" { notify(.failure, "Couldn't close agent", detail: result.reason) }
        await refreshPanes()
    }

    func focusPane(offset: Int) {
        guard case .session(let id) = selection, let list = panes[id], !list.isEmpty else { return }
        let current = list.firstIndex { $0.pane == (focusedPane[id] ?? "0") } ?? 0
        let next = (current + offset + list.count) % list.count
        withAnimation(Motion.fade) { focusedPane[id] = list[next].pane }
    }

    /// Writes a message directly to one terminal pane, or broadcasts to all active panes when `pane` is nil.
    func sendTerminalPrompt(_ text: String, sessionId: String, pane: String? = nil) async {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty, let client else { return }
        let payload = Data((trimmed + "\r").utf8)
        let targetPanes: [String]
        if let pane {
            targetPanes = [pane]
        } else if let all = panes[sessionId], !all.isEmpty {
            targetPanes = all.filter { $0.status != "done" && $0.closed != true }.map(\.pane)
        } else {
            targetPanes = ["0"]
        }
        for target in targetPanes {
            _ = try? await client.terminalWrite(sessionId: sessionId, data: payload, pane: target)
        }
        await refreshPanes()
        await refreshSessionMemory()
    }

    /// Broadcasts the shared Merkle tree root, cumulative changed files, and error provenance to one or all terminals.
    func syncMerkleContextToTerminals(sessionId: String, targetPane: String? = nil) async {
        await refreshSessionMemory()
        await refreshPanes()
        let mem = sessionMemories[sessionId]
        let list = panes[sessionId] ?? []
        let root = String((mem?.merkleRoot ?? list.first?.merkleRoot ?? "unknown").prefix(12))
        let modCount = (mem?.cumulativeDiff?.added.count ?? 0)
            + (mem?.cumulativeDiff?.modified.count ?? 0)
            + (mem?.cumulativeDiff?.removed.count ?? 0)
        let activeNames = list.filter { $0.status != "done" }.map { "\($0.name)#\($0.pane)(\($0.status))" }.joined(separator: ", ")
        var summary = "[Odessus Shared Merkle Bus] Root=\(root) | ChangedFiles=\(modCount) | ActiveTerminals=[\(activeNames)] | Inspect .odessus/session_memory.json for shared Merkle tree & diffs."
        if let err = mem?.errorProvenance, err.hasError {
            let culprits = err.culpritPaths.prefix(4).joined(separator: ", ")
            summary += " | ErrorProvenance(stage=\(err.failedStage ?? 0), exit=\(err.exitCode), culprits=[\(culprits)])"
        }
        await sendTerminalPrompt(summary, sessionId: sessionId, pane: targetPane)
    }

    // MARK: Isolation

    func loadIsolationOptions(for profileId: String?) async {
        guard let client, let profileId else { return }
        if let document = try? await client.isolationOptions(profileId: profileId), let options = document.options {
            isolationOptions[profileId] = options
            if draft.profileId == profileId, draft.isolation != "trusted_host",
               options.first(where: { $0.mode == draft.isolation })?.available != true {
                draft.isolation = "trusted_host"
            }
        }
    }

    func startContainerRuntime() async {
        guard let result = await performAction("runtime-start", { try await $0.startContainerRuntime() }) else { return }
        if result.status == "ready" {
            notify(.info, "Starting the container runtime…", detail: "Isolation becomes available once it's up.")
            for _ in 0..<15 {
                try? await Task.sleep(for: .seconds(2))
                if let info = try? await client?.containerRuntime(), info.available == true {
                    runtime = info
                    notify(.success, "Docker is ready", detail: [info.kind, info.version].compactMap { $0 }.joined(separator: " "))
                    await loadIsolationOptions(for: draft.profileId)
                    return
                }
            }
        } else {
            notify(.failure, "Couldn't start Docker", detail: result.reason)
        }
    }

    func startControlStore() async {
        guard let result = await performAction("store-start", { try await $0.startControlStore() }) else { return }
        if result.status == "ready" {
            await refresh()
            await loadProfiles()
            notify(.success, "PostgreSQL control store is ready")
        } else {
            notify(.failure, "Couldn't start PostgreSQL", detail: result.reason)
        }
    }

    // MARK: Titles

    /// A readable title: the first line of the prompt typed in this app
    /// (kept only on this Mac), else the agent and when it started.
    func title(for session: ManagedSession) -> String {
        if let stored = (UserDefaults.standard.dictionary(forKey: "sessionTitles") as? [String: String])?[session.id] {
            return stored
        }
        let agent = profile(session.profileId)?.name ?? "Agent"
        if session.isIsolated { return "\(agent) in a container" }
        return isTerminal(session.id) ? "\(agent) terminal" : "\(agent) run"
    }

    func rememberTitle(_ prompt: String, for sessionId: String) {
        let line = prompt.split(whereSeparator: \.isNewline).first.map(String.init)?
            .trimmingCharacters(in: .whitespaces) ?? ""
        guard !line.isEmpty else { return }
        var titles = (UserDefaults.standard.dictionary(forKey: "sessionTitles") as? [String: String]) ?? [:]
        titles[sessionId] = line.count > 64 ? String(line.prefix(63)) + "…" : line
        UserDefaults.standard.set(titles, forKey: "sessionTitles")
    }

    // MARK: Tabs

    func selectTab(_ index: Int) {
        guard openTabs.indices.contains(index) else { return }
        withAnimation(Motion.snappy) { selection = .session(openTabs[index]) }
    }

    func cycleTab(_ offset: Int) {
        guard !openTabs.isEmpty else { return }
        let current: Int
        if case .session(let id) = selection, let index = openTabs.firstIndex(of: id) { current = index } else { current = -1 }
        selectTab((current + offset + openTabs.count) % openTabs.count)
    }

    func closeSelectedTab() {
        if case .session(let id) = selection { withAnimation(Motion.snappy) { closeTab(id) } }
    }

    func stopSelectedSession() {
        if case .session(let id) = selection, session(id)?.isActive == true { sheet = .cancelSession(id) }
    }
}
