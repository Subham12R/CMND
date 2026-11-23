import AppKit
import Foundation
import OdessusKit
import SwiftUI

enum ActiveSheet: Identifiable, Equatable {
    case trust
    case cancelSession(String)
    case decideApproval(Approval, ApprovalVerdict)
    case connectProfile(AgentProfile)
    case shortcuts

    var id: String {
        switch self {
        case .trust: "trust"
        case .cancelSession(let id): "cancel-\(id)"
        case .decideApproval(let approval, let verdict): "approval-\(approval.id)-\(verdict.rawValue)"
        case .connectProfile(let profile): "connect-\(profile.id)"
        case .shortcuts: "shortcuts"
        }
    }
}

struct Toast: Identifiable, Equatable {
    enum Kind { case success, info, failure }
    let id = UUID()
    let kind: Kind
    let title: String
    var detail: String?
}

/// Prompts go over a 64 KiB request boundary; keep a generous margin.
let maxPromptCharacters = 20_000

extension AppModel {
    // MARK: Feedback

    func notify(_ kind: Toast.Kind, _ title: String, detail: String? = nil) {
        let toast = Toast(kind: kind, title: title, detail: detail)
        withAnimation(.spring(duration: 0.35, bounce: 0.15)) { toasts.append(toast) }
        Task { [weak self] in
            try? await Task.sleep(for: kind == .failure ? .seconds(7) : .seconds(4))
            self?.dismiss(toast.id)
        }
    }

    func dismiss(_ id: UUID) {
        withAnimation(.easeOut(duration: 0.2)) { toasts.removeAll { $0.id == id } }
    }

    func performAction<T>(_ key: String, _ work: (AdapterClient) async throws -> T) async -> T? {
        await perform(key, work)
    }

    private func perform<T>(_ key: String, _ work: (AdapterClient) async throws -> T) async -> T? {
        guard let client else {
            notify(.failure, "Not connected", detail: "Reconnect to the control plane and try again.")
            return nil
        }
        inFlight.insert(key)
        defer { inFlight.remove(key) }
        do {
            return try await work(client)
        } catch {
            notify(.failure, "Request failed", detail: error.localizedDescription)
            return nil
        }
    }

    // MARK: Profiles

    var connectedProfiles: [AgentProfile] {
        (profiles?.profiles ?? []).filter(\.isConnected)
    }

    /// Display label that tells duplicate installs of the same CLI apart.
    func label(for profile: AgentProfile) -> String {
        let all = profiles?.profiles ?? []
        guard all.filter({ $0.name == profile.name }).count > 1 else { return profile.name }
        let parts = profile.executable.split(separator: "/")
        let hint = parts.reversed().dropFirst().first { $0.contains(where: \.isNumber) } ?? parts.dropLast().last ?? ""
        return "\(profile.name) (\(hint))"
    }

    /// Opens the new-session page, optionally preset to a project or agent.
    func startNewSession(repository: String? = nil, profileId: String? = nil) {
        if let repository { draft.repository = repository }
        if let profileId { draft.profileId = profileId }
        withAnimation(Motion.snappy) { selection = .newSession }
    }

    /// Projects the operator has used, most recent first, de-duplicated.
    var knownRepositories: [String] {
        var seen = Set<String>()
        return (recentRepositories + projects.map(\.repository)).filter { seen.insert($0).inserted }
    }

    func profile(_ id: String) -> AgentProfile? {
        profiles?.profiles?.first { $0.id == id }
    }

    func loadProfiles() async {
        guard let client else { return }
        if let document = try? await client.profiles() { profiles = document }
        if let models = try? await client.routerModels() { routerModels = models }
    }

    func probe(_ profile: AgentProfile) async {
        guard let result = await perform("probe-\(profile.id)", { try await $0.probeProfile(id: profile.id) }) else { return }
        report(result, verb: "Checked")
    }

    /// Connecting requires a passing executable probe, so probe first when needed.
    func connect(_ profile: AgentProfile) async {
        let key = "connect-\(profile.id)"
        if profile.readiness != "executable_ready" {
            guard let probed = await perform(key, { try await $0.probeProfile(id: profile.id) }) else { return }
            guard probed.status == "ready", probed.profile?.readiness == "executable_ready" else {
                notify(.failure, "\(profile.name) didn't pass its check",
                       detail: probed.reason ?? "Its version command failed; it can't be connected.")
                await loadProfiles()
                return
            }
        }
        guard let result = await perform(key, {
            try await $0.connectProfile(id: profile.id, operatorConfirmed: true)
        }) else { return }
        report(result, verb: "Connected")
    }

    func registerCustomAgent(path: String, arguments: String) async -> Bool {
        let args = arguments.split(whereSeparator: \.isWhitespace).map(String.init)
        guard let result = await perform("custom", { try await $0.registerCustomProfile(path: path, launchArgs: args) }) else { return false }
        report(result, verb: "Added")
        return result.status == "ready"
    }

    private func report(_ result: ProfileActionResult, verb: String) {
        if result.status == "ready", let profile = result.profile {
            notify(.success, "\(verb) \(profile.name)", detail: "Readiness: \(profile.readiness.replacingOccurrences(of: "_", with: " "))")
        } else {
            notify(.failure, "Agent action blocked", detail: result.reason)
        }
        Task { await loadProfiles() }
    }

    // MARK: Sessions

    /// Launches through the control plane. If the only obstacle is the
    /// trusted-host acknowledgement, the request is parked and the trust sheet
    /// opens; nothing runs until the operator acknowledges.
    func launch(_ request: LaunchRequest) async -> Bool {
        isLaunching = true
        defer { isLaunching = false }
        guard let result = await perform("launch", {
            try await $0.launchSession(request, trustedHostConfirmed: trustedHostAcknowledged)
        }) else { return false }

        if result.needsTrustedHostAcknowledgement {
            pendingLaunch = request
            pendingPipeline = nil
            sheet = .trust
            return false
        }
        guard let session = result.session, result.status != "blocked", result.status != "unavailable" else {
            let denied = result.decision?.deniedCapabilities?.joined(separator: ", ")
            notify(.failure, "Launch blocked", detail: [result.reason, denied.map { "Denied: \($0)" }].compactMap { $0 }.joined(separator: " · "))
            return false
        }
        pendingLaunch = nil
        if !request.prompt.isEmpty {
            launchedPrompts[session.id] = request.prompt
            rememberTitle(request.prompt, for: session.id)
        }
        if request.interactive { terminalSessions.insert(session.id) }
        remember(repository: request.repository)
        await refresh()
        withAnimation(.snappy) { selection = .session(session.id) }
        notify(.success, "Session \(session.shortId) started", detail: Theme.displayMode(session.isolationMode))
        return true
    }

    func launchPipeline(
        repository: String,
        stages: [PipelineStageSpec],
        objective: String,
        interactive: Bool,
        customNeeds: CustomPolicyNeedsRequest? = nil
    ) async -> Bool {
        isLaunching = true
        defer { isLaunching = false }
        guard let result = await perform("launch-pipeline", {
            try await $0.launchPipeline(
                repository: repository,
                stages: stages,
                objective: objective,
                trustedHostConfirmed: trustedHostAcknowledged,
                interactive: interactive,
                customNeeds: customNeeds
            )
        }) else { return false }

        if result.needsTrustedHostAcknowledgement {
            pendingPipeline = (repository, stages, objective, customNeeds)
            pendingLaunch = nil
            sheet = .trust
            return false
        }
        guard let session = result.session, result.status != "blocked", result.status != "unavailable" else {
            let denied = result.decision?.deniedCapabilities?.joined(separator: ", ")
            notify(.failure, "Pipeline blocked", detail: [result.reason, denied.map { "Denied: \($0)" }].compactMap { $0 }.joined(separator: " · "))
            return false
        }
        pendingPipeline = nil
        if !objective.isEmpty {
            launchedPrompts[session.id] = objective
            rememberTitle(objective, for: session.id)
        }
        if interactive || stages.contains(where: \.interactive) {
            terminalSessions.insert(session.id)
        }
        remember(repository: repository)
        await refresh()
        withAnimation(.snappy) { selection = .session(session.id) }
        notify(.success, "Pipeline \(session.shortId) started", detail: "\(stages.count) consecutive harnesses")
        return true
    }

    func evaluateDraftPolicy() async {
        guard let client else { return }
        let trimmed = draft.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            policyPreview = nil
            return
        }
        let harnessName = draft.profileId.flatMap { profile($0)?.name }
        if let preview = try? await client.evaluatePolicy(
            prompt: trimmed,
            preset: draft.preset,
            focusProfileId: draft.profileId,
            focusHarnessName: harnessName,
            allowHosts: draft.customAllowHosts.isEmpty ? nil : draft.customAllowHosts
        ), preview.isReady {
            withAnimation(Motion.fade) { policyPreview = preview }
        }
    }

    /// Records the operator's acknowledgement and resumes a parked launch.
    func closeSheets() {
        sheet = nil
        settingsSheet = nil
    }

    func acknowledgeTrustedHost(resume: Bool) async {
        trustedHostAcknowledged = true
        closeSheets()
        if resume, let agent = pendingAgent {
            await addAgent(sessionId: agent.sessionId, profileId: agent.profileId)
            return
        }
        if resume, let pipeline = pendingPipeline {
            _ = await launchPipeline(
                repository: pipeline.repository,
                stages: pipeline.stages,
                objective: pipeline.objective,
                interactive: pipeline.stages.contains(where: \.interactive),
                customNeeds: pipeline.customNeeds
            )
            return
        }
        guard resume, let request = pendingLaunch else {
            notify(.info, "Trusted-host launches allowed", detail: "Until Odessus quits.")
            return
        }
        _ = await launch(request)
    }

    func isTerminal(_ sessionId: String) -> Bool {
        terminalSessions.contains(sessionId) || evidence[sessionId]?.terminal == true
    }

    func revokeTrustedHost() {
        trustedHostAcknowledged = false
        notify(.info, "Trusted-host acknowledgement revoked")
    }

    func cancel(sessionId: String, reason: String) async {
        guard let result = await perform("cancel-\(sessionId)", { try await $0.cancelSession(id: sessionId, reason: reason) }) else { return }
        if result.status == "ready" {
            notify(.success, "Session \(String(sessionId.prefix(8))) cancelled")
        } else {
            notify(.failure, "Cancel failed", detail: result.reason)
        }
        await refresh()
    }

    func deleteSession(sessionId: String) async {
        guard let result = await perform("delete-\(sessionId)", { try await $0.deleteSession(id: sessionId) }) else { return }
        if result.status == "ready" {
            removeCachedSession(sessionId)
            await refresh()
            notify(.success, "Conversation removed")
        } else {
            notify(.failure, "Couldn't remove conversation", detail: result.reason)
        }
    }

    func decide(_ approval: Approval, _ verdict: ApprovalVerdict, reason: String) async {
        guard let result = await perform("approval-\(approval.id)", {
            try await $0.decideApproval(id: approval.id, verdict: verdict, reason: reason)
        }) else { return }
        if result.status == "ready" {
            notify(.success, verdict == .approve ? "Approved \(approval.capability)" : "Denied \(approval.capability)",
                   detail: approval.requestingAgent)
        } else {
            notify(.failure, "Decision not recorded", detail: result.reason)
        }
        await refresh()
    }

    // MARK: Repositories

    var defaultRepository: String? {
        recentRepositories.first ?? (Bundle.main.object(forInfoDictionaryKey: "OdessusRepositoryPath") as? String)
    }

    var recentRepositories: [String] {
        UserDefaults.standard.stringArray(forKey: "recentRepositories") ?? []
    }

    func remember(repository: String) {
        var recent = recentRepositories.filter { $0 != repository }
        recent.insert(repository, at: 0)
        UserDefaults.standard.set(Array(recent.prefix(8)), forKey: "recentRepositories")
    }
}
