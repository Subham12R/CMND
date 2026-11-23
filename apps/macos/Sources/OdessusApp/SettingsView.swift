import AppKit
import OdessusKit
import SwiftUI

enum SettingsOpener {
    @MainActor static func open() {
        NSApp.sendAction(Selector(("showSettingsWindow:")), to: nil, from: nil)
        NSApp.activate(ignoringOtherApps: true)
    }
}

struct SettingsView: View {
    @Environment(AppModel.self) private var model
    @State private var tab: Tab = .agents

    enum Tab: String, CaseIterable, Identifiable {
        case general = "General", agents = "Agents", safety = "Trust & safety", controlPlane = "Control plane"
        var id: String { rawValue }
        var symbol: String {
            switch self {
            case .general: "paintbrush"
            case .agents: "person.2"
            case .safety: "shield.lefthalf.filled"
            case .controlPlane: "server.rack"
            }
        }
    }

    var body: some View {
        @Bindable var model = model
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(Tab.allCases) { item in
                    Button { withAnimation(Motion.fade) { tab = item } } label: {
                        HStack(spacing: 8) {
                            Image(systemName: item.symbol).font(.system(size: 12)).frame(width: 16)
                            Text(item.rawValue)
                            Spacer()
                        }
                        .padding(.horizontal, 10).frame(height: 30)
                    }
                    .buttonStyle(RowButtonStyle(isSelected: tab == item))
                }
                Spacer()
            }
            .padding(10)
            .frame(width: 190)
            .background(Theme.sidebar)
            VLine()
            Group {
                switch tab {
                case .general: GeneralSettings()
                case .agents: AgentsSettings()
                case .safety: SafetySettings()
                case .controlPlane: ControlPlaneSettings()
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(Theme.background)
            .transition(.opacity)
            .id(tab)
        }
        .font(Theme.body)
        .foregroundStyle(Theme.foreground)
        .frame(width: 760, height: 520)
        .overlay { ToastStack() }
        .sheet(item: $model.settingsSheet) { SheetHost(sheet: $0) }
        .task { await model.loadProfiles() }
    }
}

private struct SettingsPage<Content: View>: View {
    let title: String
    let subtitle: String
    @ViewBuilder var content: Content

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(title).font(.system(size: 17, weight: .semibold))
                    Text(subtitle).font(Theme.small).foregroundStyle(Theme.muted)
                        .fixedSize(horizontal: false, vertical: true)
                }
                content
            }
            .padding(24)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

// MARK: - Agents

private struct AgentsSettings: View {
    @Environment(AppModel.self) private var model
    @State private var customPath = ""
    @State private var customArgs = ""
    @State private var addingCustom = false

    var body: some View {
        SettingsPage(title: "Agents", subtitle: "Agent CLIs found on this Mac. Only connected agents can be launched.") {
            if let document = model.profiles, document.status != "ready" {
                EmptyState(symbol: "exclamationmark.triangle", title: "Agents unavailable", detail: document.reason)
                    .frame(height: 200)
            } else if let profiles = model.profiles?.profiles {
                VStack(spacing: 0) {
                    ForEach(sorted(profiles)) { profile in
                        AgentRow(profile: profile)
                        if profile.id != sorted(profiles).last?.id { HLine() }
                    }
                }
                .card()
                .animation(Motion.snappy, value: profiles)
            } else {
                HStack { ProgressView().controlSize(.small); Text("Discovering agents…").foregroundStyle(Theme.muted) }
            }

            VStack(alignment: .leading, spacing: 10) {
                Button {
                    withAnimation(Motion.snappy) { addingCustom.toggle() }
                } label: {
                    Label("Add a custom agent", systemImage: addingCustom ? "chevron.down" : "plus")
                }
                .buttonStyle(.quietAction)

                if addingCustom {
                    VStack(alignment: .leading, spacing: 8) {
                        HStack(spacing: 8) {
                            TextField("/absolute/path/to/agent", text: $customPath).themedField()
                            Button("Choose…") { if let path = chooseExecutable() { customPath = path } }
                                .buttonStyle(.secondaryAction)
                        }
                        TextField("Launch arguments, e.g. --print {prompt}", text: $customArgs).themedField()
                        HStack {
                            Text("{prompt} and {workspace} are substituted at launch.")
                                .font(Theme.caption).foregroundStyle(Theme.subtle)
                            Spacer()
                            Button("Add") {
                                Task {
                                    if await model.registerCustomAgent(path: customPath, arguments: customArgs) {
                                        withAnimation(Motion.snappy) {
                                            customPath = ""; customArgs = ""; addingCustom = false
                                        }
                                    }
                                }
                            }
                            .buttonStyle(.primaryAction)
                            .disabled(!customPath.hasPrefix("/") || model.inFlight.contains("custom"))
                        }
                    }
                    .padding(14)
                    .card()
                    .transition(.opacity.combined(with: .move(edge: .top)))
                }
            }
        }
    }

    private func sorted(_ profiles: [AgentProfile]) -> [AgentProfile] {
        let rank = ["connected": 0, "executable_ready": 1, "detected": 2, "unavailable": 3]
        return profiles.sorted { (rank[$0.readiness] ?? 9, $0.name) < (rank[$1.readiness] ?? 9, $1.name) }
    }
}

private struct AgentRow: View {
    @Environment(AppModel.self) private var model
    let profile: AgentProfile
    @State private var hovering = false

    var body: some View {
        let busy = model.inFlight.contains("probe-\(profile.id)") || model.inFlight.contains("connect-\(profile.id)")
        HStack(spacing: 12) {
            ReadinessDot(readiness: profile.readiness)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(profile.name).font(Theme.body.weight(.medium))
                    Text(readinessTitle).font(Theme.caption).foregroundStyle(Theme.muted)
                }
                Text(profile.executable).font(Theme.monoSmall).foregroundStyle(Theme.subtle)
                    .lineLimit(1).truncationMode(.middle)
                    .help(profile.executable)
            }
            Spacer(minLength: 8)
            if busy {
                ProgressView().controlSize(.small).transition(.opacity)
            } else {
                Button("Check") { Task { await model.probe(profile) } }
                    .buttonStyle(.quietAction)
                    .opacity(hovering ? 1 : 0.6)
                if !profile.isConnected && profile.readiness != "unavailable" {
                    Button("Connect") { model.settingsSheet = .connectProfile(profile) }
                        .buttonStyle(.secondaryAction)
                }
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 10)
        .background(hovering ? Theme.hover.opacity(0.6) : .clear)
        .onHover { over in withAnimation(Motion.fade) { hovering = over } }
        .animation(Motion.snappy, value: busy)
        .animation(Motion.snappy, value: profile.readiness)
    }

    private var readinessTitle: String {
        if profile.missing == true { return "Executable missing · reinstall or remove" }
        return switch profile.readiness {
        case "connected": "Connected"
        case "executable_ready": "Checked · not connected"
        case "detected": "Found · not checked"
        case "unavailable": "Unavailable"
        default: profile.readiness
        }
    }
}

struct ReadinessDot: View {
    let readiness: String
    var body: some View {
        let color: Color = switch readiness {
        case "connected": .green
        case "executable_ready": .blue
        case "unavailable": .red
        default: Theme.subtle
        }
        Circle().fill(color).frame(width: 7, height: 7)
    }
}

// MARK: - Trust & safety

private struct SafetySettings: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        SettingsPage(title: "Trust & safety", subtitle: "How sessions launched from this app are allowed to run.") {
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 12) {
                    Image(systemName: model.trustedHostAcknowledged ? "lock.open.fill" : "lock.fill")
                        .font(.system(size: 14, weight: .semibold))
                        .foregroundStyle(model.trustedHostAcknowledged ? .orange : .green)
                        .frame(width: 32, height: 32)
                        .background((model.trustedHostAcknowledged ? Color.orange : Color.green).opacity(0.12),
                                    in: RoundedRectangle(cornerRadius: 8))
                        .contentTransition(.symbolEffect(.replace))
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Trusted-host launches").font(Theme.body.weight(.medium))
                        Text(model.trustedHostAcknowledged
                             ? "Allowed until Odessus quits. Agents run on this Mac without isolation."
                             : "Ask before every app session. Nothing runs until you acknowledge.")
                            .font(Theme.small).foregroundStyle(Theme.muted)
                    }
                    Spacer()
                    if model.trustedHostAcknowledged {
                        Button("Revoke") { withAnimation(Motion.snappy) { model.revokeTrustedHost() } }
                            .buttonStyle(.secondaryAction)
                    } else {
                        Button("Allow…") { model.pendingLaunch = nil; model.settingsSheet = .trust }
                            .buttonStyle(.secondaryAction)
                    }
                }
                .padding(14)
                .card()
                .animation(Motion.snappy, value: model.trustedHostAcknowledged)

                Text("Trusted-host acknowledgements last only for this app session and are never saved to disk. You can also run agents in Docker containers or Docker Sandboxes (sbx) microVMs with prompt-derived network and workspace policy enforcement.")
                    .font(Theme.caption).foregroundStyle(Theme.subtle)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }
}

// MARK: - General

private struct GeneralSettings: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        @Bindable var model = model
        SettingsPage(title: "Appearance", subtitle: "Match macOS or lock Odessus and its embedded terminals to Light or Dark mode.") {
            VStack(alignment: .leading, spacing: 14) {
                HStack(spacing: 12) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Theme").font(Theme.body.weight(.medium))
                        Text("Applies across the workspace sidebar, floating composer, inspector, and SwiftTerm panes.")
                            .font(Theme.small).foregroundStyle(Theme.muted)
                    }
                    Spacer()
                    Picker("Theme", selection: $model.appearanceMode) {
                        ForEach(AppearanceMode.allCases) { mode in
                            Label(mode.label, systemImage: mode.symbol).tag(mode)
                        }
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .frame(width: 220)
                }
                .padding(14)
                .card()
            }
        }
    }
}

// MARK: - Control plane

private struct ControlPlaneSettings: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        SettingsPage(title: "Control plane", subtitle: "The local Odessus adapter this app talks to.") {
            VStack(spacing: 0) {
                row("Connection") {
                    HStack(spacing: 6) {
                        StatusDot(color: connectionColor)
                        Text(connectionText).foregroundStyle(Theme.muted)
                    }
                }
                HLine()
                row("Isolation backend") {
                    Text(backendText).foregroundStyle(Theme.muted).lineLimit(2)
                }
                HLine()
                row("Local router") {
                    Text(routerText).foregroundStyle(Theme.muted).lineLimit(2)
                }
            }
            .card()
            HStack {
                Button("Reconnect") { Task { await model.connect() } }
                    .buttonStyle(.secondaryAction)
                Button("Refresh") { Task { await model.refresh(); await model.loadProfiles() } }
                    .buttonStyle(.quietAction)
            }
        }
    }

    private func row<Content: View>(_ label: String, @ViewBuilder content: () -> Content) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(label).frame(width: 140, alignment: .leading)
            content()
            Spacer()
        }
        .font(Theme.body)
        .padding(.horizontal, 14).padding(.vertical, 11)
    }

    private var connectionColor: Color {
        switch model.connection {
        case .connected: .green
        case .connecting: Theme.subtle
        case .failed: .red
        }
    }

    private var connectionText: String {
        switch model.connection {
        case .connected: "Connected"
        case .connecting: "Connecting…"
        case .failed(let reason): reason
        }
    }

    private var backendText: String {
        guard let backend = model.overview?.hostBackend, let mode = backend.mode else { return "Unknown" }
        let title = IsolationLabel.describe(mode).title
        return backend.ready == true ? "\(title) · ready" : "\(title) · not ready" + (backend.issues.first.map { " (\($0))" } ?? "")
    }

    private var routerText: String {
        guard let router = model.routerModels else { return "Not loaded" }
        if router.status != "ready" { return router.reason ?? "Unavailable" }
        return router.activeModel ?? (router.models ?? []).joined(separator: ", ")
    }
}
