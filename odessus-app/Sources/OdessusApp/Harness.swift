import AppKit
import OdessusKit
import SwiftUI

// The harness controls: pick the project, the agent CLI and the execution mode,
// then run. Every option listed comes from the control plane.

/// Pill that opens a menu; same chrome as the composer pills.
struct PillMenu<Label: View, Content: View>: View {
    @ViewBuilder var content: Content
    @ViewBuilder var label: Label
    @State private var hovering = false

    var body: some View {
        Menu { content } label: {
            HStack(spacing: 6) {
                label
                Image(systemName: "chevron.down").font(.system(size: 8, weight: .bold)).foregroundStyle(Theme.subtle)
            }
            .padding(.horizontal, 12)
            .modifier(PillBackground(hovering: hovering))
            .contentShape(Capsule())
        }
        .menuStyle(.button)
        .buttonStyle(.plain)
        .menuIndicator(.hidden)
        .fixedSize()
        .onHover { over in withAnimation(Motion.fade) { hovering = over } }
    }
}

struct AgentMenu: View {
    @Environment(AppModel.self) private var model
    @Binding var profileId: String?

    var body: some View {
        let selected = profileId.flatMap { model.profile($0) }
        let connected = model.connectedProfiles
        let others = (model.profiles?.profiles ?? []).filter { !$0.isConnected && $0.missing != true }
        PillMenu {
            if connected.isEmpty {
                Text(model.profiles == nil ? "Discovering agents…" : "No connected agents")
            } else {
                Section("Connected") {
                    ForEach(connected) { profile in
                        Button {
                            withAnimation(Motion.fade) { profileId = profile.id }
                        } label: {
                            if profile.id == profileId {
                                Label(model.label(for: profile), systemImage: "checkmark")
                            } else {
                                Text(model.label(for: profile))
                            }
                        }
                    }
                }
            }
            if !others.isEmpty {
                Section("Not connected") {
                    ForEach(others) { profile in
                        Button("Connect \(model.label(for: profile))…") { model.sheet = .connectProfile(profile) }
                    }
                }
            }
            Divider()
            Button("Manage agents…") { SettingsOpener.open() }
        } label: {
            HStack(spacing: 6) {
                Circle().fill(selected?.isConnected == true ? Color.green : Theme.subtle).frame(width: 6, height: 6)
                Text(selected.map { model.label(for: $0) } ?? "Choose agent")
                    .font(.system(size: 13, weight: .medium)).lineLimit(1)
            }
        }
        .help(selected?.executable ?? "Choose which agent CLI runs the task")
    }
}

struct ProjectMenu: View {
    @Environment(AppModel.self) private var model
    @Binding var repository: String?

    var body: some View {
        Menu {
            let known = model.knownRepositories
            if !known.isEmpty {
                Section("Projects") {
                    ForEach(known, id: \.self) { path in
                        Button {
                            withAnimation(Motion.fade) { repository = path }
                        } label: {
                            if path == repository {
                                Label(name(path), systemImage: "checkmark")
                            } else {
                                Text(name(path))
                            }
                        }
                    }
                }
            }
            Button("Choose folder…") { if let path = chooseDirectory(startingAt: repository) { repository = path } }
        } label: {
            HStack(spacing: 6) {
                Image(systemName: "folder").font(.system(size: 12))
                Text(repository.map(name) ?? "Choose project").font(.system(size: 13, weight: .medium))
                Image(systemName: "chevron.down").font(.system(size: 8, weight: .bold)).foregroundStyle(Theme.subtle)
            }
            .foregroundStyle(repository == nil ? Theme.muted : Theme.foreground)
            .contentShape(Rectangle())
        }
        .menuStyle(.button)
        .buttonStyle(.plain)
        .menuIndicator(.hidden)
        .fixedSize()
        .help(repository ?? "Choose the repository the agent works on (it gets a working copy)")
    }

    private func name(_ path: String) -> String {
        let last = URL(fileURLWithPath: path).lastPathComponent
        return last.isEmpty ? path : last
    }
}

/// Where the agent runs. Options come from the control plane per agent; an
/// unavailable mode is listed with its exact reason, never hidden or faked.
struct IsolationMenu: View {
    @Environment(AppModel.self) private var model
    @Binding var isolation: String
    let profileId: String?

    var body: some View {
        let options = profileId.flatMap { model.isolationOptions[$0] } ?? []
        let docker = options.first { $0.mode == "docker" }
        PillMenu {
            Section("Run this agent") {
                Button { select("trusted_host") } label: {
                    Label("On this Mac — not isolated", systemImage: isolation == "trusted_host" ? "checkmark" : "laptopcomputer")
                }
                if let docker, docker.available {
                    Button { select("docker") } label: {
                        Label("In a Docker container — isolated, headless", systemImage: isolation == "docker" ? "checkmark" : "shippingbox")
                    }
                } else {
                    Button {} label: {
                        Label("Docker container — \(docker?.reason ?? "checking…")", systemImage: "shippingbox")
                    }
                    .disabled(true)
                    if let fix = docker?.fix, docker?.canStartRuntime != true {
                        Text("Fix: \(fix)")
                    }
                }
            }
            if docker?.canStartRuntime == true {
                Button("\(docker?.fix ?? "Start Docker")") { Task { await model.startContainerRuntime() } }
            }
            Divider()
            if model.trustedHostAcknowledged {
                Button("Revoke trusted-host acknowledgement") { model.revokeTrustedHost() }
            } else {
                Button("About running on this Mac…") { model.pendingLaunch = nil; model.sheet = .trust }
            }
        } label: {
            HStack(spacing: 6) {
                if isolation == "docker" {
                    Image(systemName: "lock.fill").font(.system(size: 10, weight: .semibold)).foregroundStyle(.blue)
                    Text("Docker").font(.system(size: 13, weight: .medium))
                } else {
                    Image(systemName: model.trustedHostAcknowledged ? "lock.open.fill" : "exclamationmark.triangle.fill")
                        .font(.system(size: 10, weight: .semibold)).foregroundStyle(.orange)
                    Text("This Mac").font(.system(size: 13, weight: .medium))
                }
            }
        }
        .help(isolation == "docker"
              ? "Isolated: hardened container, only the agent's provider is reachable, key injected from your secret store"
              : "Not isolated: the agent runs directly on this Mac as you")
        .task(id: profileId) { await model.loadIsolationOptions(for: profileId) }
    }

    private func select(_ mode: String) {
        withAnimation(Motion.snappy) { isolation = mode }
    }
}

// MARK: - New session page

struct NewSessionView: View {
    @Environment(AppModel.self) private var model
    @FocusState private var focused: Bool

    var body: some View {
        @Bindable var model = model
        VStack(spacing: 0) {
            Spacer()
            VStack(spacing: 18) {
                Image(systemName: "shield.lefthalf.filled")
                    .font(.system(size: 56, weight: .thin))
                    .foregroundStyle(Theme.subtle.opacity(0.6))
                Text(greeting)
                    .font(.system(size: 24, weight: .medium))
                    .multilineTextAlignment(.center)
            }
            .padding(.horizontal, 24)
            Spacer()
            HarnessComposer(
                repository: $model.draft.repository,
                profileId: $model.draft.profileId,
                prompt: $model.draft.prompt,
                placeholder: model.draft.isolation == "docker"
                    ? "Describe a task — it runs in an isolated container…"
                    : model.draft.terminal
                        ? "Optional first message — the agent's own terminal opens either way…"
                        : "Describe a task for a headless run…",
                showsProject: true,
                terminal: $model.draft.terminal,
                isolation: $model.draft.isolation,
                onSubmit: submit
            )
            .focused($focused)
            .padding(.horizontal, 24)
            .padding(.bottom, 22)
            .frame(maxWidth: 820)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .onAppear {
            if model.draft.repository == nil { model.draft.repository = model.defaultRepository }
            if model.draft.profileId == nil || model.profile(model.draft.profileId!)?.isConnected != true {
                model.draft.profileId = model.connectedProfiles.first?.id
            }
            focused = true
        }
        .onChange(of: model.profiles) {
            if model.draft.profileId == nil { model.draft.profileId = model.connectedProfiles.first?.id }
        }
    }

    private var greeting: String {
        let first = NSFullUserName().split(separator: " ").first.map(String.init) ?? ""
        return first.isEmpty ? "What should an agent do next?" : "Good to see you, \(first). What's next?"
    }

    private func submit() async {
        guard let repository = model.draft.repository, let profileId = model.draft.profileId else { return }
        let prompt = model.draft.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        let request = LaunchRequest(profileId: profileId, repository: repository, prompt: prompt,
                                    interactive: model.draft.terminal, isolation: model.draft.isolation)
        if await model.launch(request) { model.draft.prompt = "" }
    }
}

/// The composer used both for new sessions and under a session transcript.
struct HarnessComposer: View {
    @Environment(AppModel.self) private var model
    @Binding var repository: String?
    @Binding var profileId: String?
    @Binding var prompt: String
    var placeholder: String
    var showsProject: Bool
    var evidenceDirectory: String?
    /// When bound, shows the Terminal / Headless switch.
    var terminal: Binding<Bool>? = nil
    /// When bound, shows the isolation selector instead of a fixed label.
    var isolation: Binding<String>? = nil
    var onSubmit: () async -> Void
    @FocusState private var editorFocused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if showsProject {
                HStack {
                    ProjectMenu(repository: $repository)
                    Spacer()
                    if let issue = repositoryIssue {
                        Text(issue).font(Theme.caption).foregroundStyle(.orange).transition(.opacity)
                    }
                }
                .padding(.horizontal, 16).padding(.top, 12).padding(.bottom, 10)
                HLine()
            }
            ZStack(alignment: .topLeading) {
                if prompt.isEmpty {
                    Text(placeholder)
                        .font(.system(size: 14))
                        .foregroundStyle(Theme.subtle)
                        .padding(.top, 1).padding(.leading, 5)
                        .allowsHitTesting(false)
                }
                TextEditor(text: $prompt)
                    .font(.system(size: 14))
                    .scrollContentBackground(.hidden)
                    .scrollIndicators(.never)
                    .frame(minHeight: 40, maxHeight: 160)
                    .fixedSize(horizontal: false, vertical: true)
                    .focused($editorFocused)
                    .onKeyPress(.return, phases: .down) { press in
                        guard press.modifiers.contains(.command) else { return .ignored }
                        submit()
                        return .handled
                    }
            }
            .padding(.horizontal, 14).padding(.top, 12)
            HStack(spacing: 8) {
                if let evidenceDirectory {
                    ExpandingPill(symbol: "folder", label: "Open evidence") {
                        NSWorkspace.shared.open(URL(fileURLWithPath: evidenceDirectory, isDirectory: true))
                    }
                    .help(evidenceDirectory)
                }
                AgentMenu(profileId: $profileId)
                if let isolation {
                    IsolationMenu(isolation: isolation, profileId: profileId)
                }
                if let terminal {
                    RunStyleSwitch(terminal: terminal, forcedHeadless: isolation?.wrappedValue == "docker")
                }
                Spacer()
                if prompt.count > maxPromptCharacters / 2 {
                    Text("\(prompt.count)/\(maxPromptCharacters)").font(Theme.caption).foregroundStyle(Theme.subtle).monospacedDigit()
                }
                SendButton(ready: canSubmit, busy: model.isLaunching, action: submit)
            }
            .padding(.horizontal, 12).padding(.vertical, 10)
        }
        .background(Theme.composer, in: RoundedRectangle(cornerRadius: 18))
        .overlay(RoundedRectangle(cornerRadius: 18).strokeBorder(editorFocused ? Theme.foreground.opacity(0.18) : Theme.border))
        .shadow(color: .black.opacity(editorFocused ? 0.26 : 0.16), radius: editorFocused ? 22 : 16, y: 10)
        .animation(Motion.fade, value: editorFocused)
        .animation(Motion.snappy, value: repositoryIssue)
        .onAppear { editorFocused = true }
    }

    private var repositoryIssue: String? {
        guard let repository else { return showsProject ? nil : nil }
        var isDirectory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: repository, isDirectory: &isDirectory), isDirectory.boolValue else {
            return "Folder not found"
        }
        return nil
    }

    private var canSubmit: Bool {
        repository != nil && repositoryIssue == nil
            && profileId.flatMap { model.profile($0) }?.isConnected == true
            && ((terminal?.wrappedValue == true && isolation?.wrappedValue != "docker")
                || !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            && prompt.count <= maxPromptCharacters && !model.isLaunching
    }

    private func submit() {
        guard canSubmit else { return }
        Task { await onSubmit() }
    }
}

/// Terminal (the agent's own UI, interactive) or Headless (streamed, one-shot).
struct RunStyleSwitch: View {
    @Binding var terminal: Bool
    var forcedHeadless = false

    var body: some View {
        let showsTerminal = terminal && !forcedHeadless
        HStack(spacing: 2) {
            option("Terminal", symbol: "terminal", on: showsTerminal) { terminal = true }
                .disabled(forcedHeadless)
                .opacity(forcedHeadless ? 0.4 : 1)
            option("Headless", symbol: "text.alignleft", on: !showsTerminal) { terminal = false }
        }
        .padding(2)
        .background(Capsule().fill(Theme.pill))
        .overlay(Capsule().strokeBorder(Theme.pillBorder))
        .help(forcedHeadless
              ? "Isolated runs are headless for now; terminals run on this Mac"
              : terminal
                ? "Opens the agent's own interactive terminal: sign in, approve tools, chat"
                : "Runs once without a terminal and streams the output")
    }

    private func option(_ title: String, symbol: String, on: Bool, action: @escaping () -> Void) -> some View {
        Button {
            withAnimation(Motion.snappy) { action() }
        } label: {
            HStack(spacing: 5) {
                Image(systemName: symbol).font(.system(size: 10, weight: .semibold))
                Text(title).font(.system(size: 12, weight: .medium))
            }
            .foregroundStyle(on ? Theme.foreground : Theme.muted)
            .padding(.horizontal, 10).frame(height: 26)
            .background(Capsule().fill(on ? Theme.selected : .clear))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
    }
}
