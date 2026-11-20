import AppKit
import Foundation
import OdessusKit
import SwiftUI

// Multiple agents per session, isolation choices, titles and navigation.
extension AppModel {
    // MARK: Panes

    func refreshPanes() async {
        guard let client, case .session(let id) = selection, isTerminal(id) else { return }
        if let document = try? await client.sessionPanes(sessionId: id), let list = document.panes {
            if panes[id] != list { withAnimation(Motion.snappy) { panes[id] = list } }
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
        focusedPane[sessionId] = pane
        await refreshPanes()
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

    // MARK: Isolation

    func loadIsolationOptions(for profileId: String?) async {
        guard let client, let profileId else { return }
        if let document = try? await client.isolationOptions(profileId: profileId), let options = document.options {
            isolationOptions[profileId] = options
            if draft.profileId == profileId, draft.isolation == "docker",
               options.first(where: { $0.mode == "docker" })?.available != true {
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
