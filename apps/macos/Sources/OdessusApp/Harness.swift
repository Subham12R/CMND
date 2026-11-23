import AppKit
import OdessusKit
import SwiftUI

// The harness controls: pick the project, the agent CLI and the execution mode,
// then run. Every option listed comes from the control plane.

/// Ghost pill that opens a menu inside the borderless composer toolbar.
struct PillMenu<Label: View, Content: View>: View {
    @ViewBuilder var content: Content
    @ViewBuilder var label: Label
    @State private var hovering = false

    var body: some View {
        Menu { content } label: {
            HStack(spacing: 5) {
                label
                Image(systemName: "chevron.down").font(.system(size: 8, weight: .bold)).foregroundStyle(Theme.subtle)
            }
            .padding(.horizontal, 10)
            .frame(height: 28)
            .background(Capsule().fill(hovering ? Theme.hover : .clear))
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
    @State private var hovering = false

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
                Image(systemName: "folder.fill")
                    .font(.system(size: 11, weight: .semibold))
                    .foregroundStyle(Theme.amber)
                Text(repository.map(name) ?? "Choose project")
                    .font(.system(size: 12.5, weight: .medium))
                Image(systemName: "chevron.down")
                    .font(.system(size: 8, weight: .bold))
                    .foregroundStyle(Theme.subtle)
            }
            .foregroundStyle(repository == nil ? Theme.muted : Theme.foreground)
            .padding(.horizontal, 10)
            .frame(height: 28)
            .background(Capsule().fill(hovering ? Theme.hover : Theme.pill))
            .contentShape(Capsule())
        }
        .menuStyle(.button)
        .buttonStyle(.plain)
        .menuIndicator(.hidden)
        .fixedSize()
        .onHover { over in withAnimation(Motion.fade) { hovering = over } }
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
    var sbxMode: Binding<String>? = nil
    let profileId: String?

    var body: some View {
        let options = profileId.flatMap { model.isolationOptions[$0] } ?? []
        let docker = options.first { $0.mode == "docker" }
        let sbx = options.first { $0.mode == "docker_sandbox" }
        PillMenu {
            Section("Execution Environment") {
                Button { select("trusted_host") } label: {
                    Label("This Mac", systemImage: isolation == "trusted_host" ? "checkmark" : "laptopcomputer")
                }

                if let docker, docker.available {
                    Button { select("docker") } label: {
                        Label("Docker container — isolated, headless", systemImage: isolation == "docker" ? "checkmark" : "shippingbox")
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

                if let sbx, sbx.available {
                    Button { select("docker_sandbox") } label: {
                        Label("Docker sbx MicroVM — hypervisor sandbox", systemImage: isolation == "docker_sandbox" ? "checkmark" : "lock.shield")
                    }
                } else {
                    Button {} label: {
                        Label("Docker sbx MicroVM — \(sbx?.reason ?? "checking…")", systemImage: "lock.shield")
                    }
                    .disabled(true)
                    if let fix = sbx?.fix {
                        Text("Fix: \(fix)")
                    }
                    if sbx?.fallbackMode == "docker", docker?.available == true {
                        Button("Fallback to Docker container") { select("docker") }
                    }
                }
            }

            if isolation == "docker_sandbox", let sbxMode {
                Divider()
                Section("sbx Workspace Mode") {
                    Button {
                        withAnimation(Motion.snappy) { sbxMode.wrappedValue = "direct_mount" }
                    } label: {
                        Label("Direct Mount (Live sync)", systemImage: sbxMode.wrappedValue == "direct_mount" ? "checkmark" : "folder")
                    }
                    Button {
                        withAnimation(Motion.snappy) { sbxMode.wrappedValue = "clone" }
                    } label: {
                        Label("Isolated Clone", systemImage: sbxMode.wrappedValue == "clone" ? "checkmark" : "doc.on.doc")
                    }
                }
            }

            if docker?.canStartRuntime == true {
                Divider()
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
                if isolation == "docker_sandbox" {
                    Image(systemName: "lock.shield.fill").font(.system(size: 10, weight: .semibold)).foregroundStyle(.green)
                    let modeTag = sbxMode?.wrappedValue == "clone" ? " · Clone" : ""
                    Text("Docker sbx\(modeTag)").font(.system(size: 13, weight: .medium))
                } else if isolation == "docker" {
                    Image(systemName: "lock.fill").font(.system(size: 10, weight: .semibold)).foregroundStyle(.blue)
                    Text("Docker").font(.system(size: 13, weight: .medium))
                } else {
                    Image(systemName: model.trustedHostAcknowledged ? "lock.open.fill" : "exclamationmark.triangle.fill")
                        .font(.system(size: 10, weight: .semibold)).foregroundStyle(.orange)
                    Text("This Mac").font(.system(size: 13, weight: .medium))
                }
            }
        }
        .help(isolationHelp)
        .task(id: profileId) { await model.loadIsolationOptions(for: profileId) }
    }

    private var isolationHelp: String {
        switch isolation {
        case "docker_sandbox":
            "MicroVM hypervisor isolation via Docker Sandboxes (sbx) with prompt-derived policy"
        case "docker":
            "Container isolation: only allowlisted provider hosts are reachable, key injected safely"
        default:
            "Runs directly on this Mac as your local user"
        }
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
        ZStack(alignment: .bottom) {
            IridescentAuroraWave()
                .frame(height: 290)

            VStack(spacing: 0) {
                Spacer()
                VStack(spacing: 24) {
                    VStack(spacing: 8) {
                        Text(greeting)
                            .font(.system(size: 28, weight: .semibold, design: .default))
                            .tracking(-0.4)
                            .multilineTextAlignment(.center)
                        Text("Lives on your Mac · unified memory & supervised agents")
                            .font(Theme.body)
                            .foregroundStyle(Theme.muted)
                            .multilineTextAlignment(.center)
                    }

                    HarnessComposer(
                        repository: $model.draft.repository,
                        profileId: $model.draft.profileId,
                        prompt: $model.draft.prompt,
                        placeholder: composerPlaceholder,
                        showsProject: true,
                        showsCustomNeeds: true,
                        terminal: $model.draft.terminal,
                        isolation: $model.draft.isolation,
                        sbxMode: $model.draft.sbxMode,
                        onSubmit: submit
                    )
                    .focused($focused)
                    .frame(maxWidth: 740)

                    BeautifulSuggestionsStrip { prompt in
                        withAnimation(Motion.snappy) { model.draft.prompt = prompt }
                    }
                    .padding(.top, 2)
                }
                .padding(.horizontal, 28)
                Spacer()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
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

    private var composerPlaceholder: String {
        if model.draft.pipelineProfileIds.count >= 2 {
            return "Describe the shared goal for your multi-agent pipeline…"
        }
        if model.draft.isolation != "trusted_host" {
            return "Ask anything — runs isolated with prompt-aware policy…"
        }
        return model.draft.terminal
            ? "Message agent, or press Return to open terminal…"
            : "Ask anything…"
    }

    private var greeting: String {
        let first = NSFullUserName().split(separator: " ").first.map(String.init) ?? ""
        return first.isEmpty ? "What should Odessus work on?" : "Good to see you, \(first). What's next?"
    }

    private func submit() async {
        guard let repository = model.draft.repository, let profileId = model.draft.profileId else { return }
        let prompt = model.draft.prompt.trimmingCharacters(in: .whitespacesAndNewlines)
        let focusName = model.profile(profileId)?.name
        let hasCustomNeeds = model.draft.preset != "auto_route"
            || !model.draft.customAllowHosts.isEmpty
            || model.draft.sbxMode != "direct_mount"
        let customNeeds = hasCustomNeeds
            ? CustomPolicyNeedsRequest(
                preset: model.draft.preset,
                focusProfileId: profileId,
                focusHarnessName: focusName,
                allowHosts: model.draft.customAllowHosts,
                sbxMode: model.draft.sbxMode
            )
            : nil

        if model.draft.pipelineProfileIds.count >= 2 {
            let interactive = model.draft.terminal && model.draft.isolation == "trusted_host"
            let stages = model.draft.pipelineProfileIds.enumerated().map { index, pid in
                PipelineStageSpec(
                    profileId: pid,
                    prompt: index == 0 ? prompt : "",
                    interactive: interactive,
                    name: model.profile(pid)?.name
                )
            }
            if await model.launchPipeline(
                repository: repository,
                stages: stages,
                objective: prompt,
                interactive: interactive,
                customNeeds: customNeeds
            ) {
                model.draft.prompt = ""
            }
            return
        }

        let request = LaunchRequest(
            profileId: profileId,
            repository: repository,
            prompt: prompt,
            interactive: model.draft.terminal,
            isolation: model.draft.isolation,
            preset: model.draft.preset,
            sbxMode: model.draft.sbxMode,
            customNeeds: customNeeds
        )
        if await model.launch(request) { model.draft.prompt = "" }
    }
}

/// Floating Apple-style composer used for new sessions and follow-ups.
struct HarnessComposer: View {
    @Environment(AppModel.self) private var model
    @Environment(\.colorScheme) private var colorScheme
    @Binding var repository: String?
    @Binding var profileId: String?
    @Binding var prompt: String
    var placeholder: String
    var showsProject: Bool
    var showsCustomNeeds: Bool = false
    var evidenceDirectory: String?
    /// When bound, shows the Terminal / Headless switch.
    var terminal: Binding<Bool>? = nil
    /// When bound, shows the isolation selector instead of a fixed label.
    var isolation: Binding<String>? = nil
    var sbxMode: Binding<String>? = nil
    var onSubmit: () async -> Void
    @FocusState private var editorFocused: Bool
    @State private var showsNeedsPopover = false

    private var isIsolatedMode: Bool {
        let iso = isolation?.wrappedValue ?? "trusted_host"
        return iso != "trusted_host"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if showsProject || (showsCustomNeeds && hasActiveCustomNeeds) {
                ScrollView(.horizontal) {
                    HStack(spacing: 8) {
                        if showsProject {
                            ProjectMenu(repository: $repository)
                        }
                        if showsCustomNeeds, model.draft.pipelineProfileIds.count >= 2 {
                            pipelineBanner
                        }
                        if showsCustomNeeds, model.draft.preset != "auto_route" {
                            BeautifulContextChip(
                                symbol: "slider.horizontal.3",
                                symbolColor: Theme.accent,
                                title: model.draft.preset.replacingOccurrences(of: "_", with: " "),
                                onRemove: { model.draft.preset = "auto_route" }
                            )
                        }
                        if showsCustomNeeds, !model.draft.customAllowHosts.isEmpty {
                            BeautifulContextChip(
                                symbol: "network",
                                symbolColor: Theme.added,
                                title: "\(model.draft.customAllowHosts.count) allowed host(s)",
                                badges: model.draft.customAllowHosts,
                                summaryTitle: "Explicit Egress Allowlist",
                                summaryBody: model.draft.customAllowHosts.joined(separator: "\n"),
                                onRemove: { model.draft.customAllowHosts.removeAll() }
                            )
                        }
                        if let issue = repositoryIssue {
                            Text(issue).font(Theme.caption).foregroundStyle(Theme.amber).transition(.opacity)
                        }
                    }
                    .padding(.horizontal, 14)
                    .padding(.top, 12)
                    .padding(.bottom, 2)
                }
                .scrollIndicators(.never)
            }
            ZStack(alignment: .topLeading) {
                if prompt.isEmpty {
                    Text(placeholder)
                        .font(.system(size: 14.5))
                        .foregroundStyle(Theme.subtle)
                        .padding(.top, 2).padding(.leading, 5)
                        .allowsHitTesting(false)
                }
                TextEditor(text: $prompt)
                    .font(.system(size: 14.5))
                    .scrollContentBackground(.hidden)
                    .scrollIndicators(.never)
                    .frame(minHeight: 44, maxHeight: 180)
                    .fixedSize(horizontal: false, vertical: true)
                    .focused($editorFocused)
                    .onKeyPress(.return, phases: .down) { press in
                        if press.modifiers.contains(.shift) {
                            return .ignored
                        }
                        if press.modifiers.contains(.command) || canSubmit {
                            submit()
                            return .handled
                        }
                        return .ignored
                    }
            }
            .padding(.horizontal, 14).padding(.top, 10)

            if showsCustomNeeds, let preview = model.policyPreview,
               let rationale = preview.rationale, !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                HStack(spacing: 6) {
                    Image(systemName: "checkmark.seal").font(.system(size: 10)).foregroundStyle(Theme.accent)
                    Text(rationale).font(Theme.caption).foregroundStyle(Theme.muted).lineLimit(1)
                    Spacer()
                }
                .padding(.horizontal, 16).padding(.top, 4)
            }

            HStack(spacing: 6) {
                if showsCustomNeeds {
                    Button {
                        showsNeedsPopover.toggle()
                    } label: {
                        HStack(spacing: 5) {
                            Image(systemName: "plus")
                                .font(.system(size: 11.5, weight: .semibold))
                            if hasActiveCustomNeeds {
                                Circle().fill(Theme.accent).frame(width: 5, height: 5)
                                Text(customNeedsBadge)
                                    .font(.system(size: 11, weight: .medium))
                            }
                        }
                        .foregroundStyle(Theme.muted)
                        .padding(.horizontal, hasActiveCustomNeeds ? 10 : 8)
                        .frame(height: 28)
                        .background(Capsule().fill(showsNeedsPopover ? Theme.hover : .clear))
                        .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .help("Custom needs: policy preset, sbx mode, allowlisted hosts, and consecutive pipeline")
                    .popover(isPresented: $showsNeedsPopover, arrowEdge: .top) {
                        CustomNeedsPopover()
                            .environment(model)
                    }
                }
                if let evidenceDirectory {
                    ExpandingPill(symbol: "folder", label: "Open evidence") {
                        NSWorkspace.shared.open(URL(fileURLWithPath: evidenceDirectory, isDirectory: true))
                    }
                    .help(evidenceDirectory)
                }
                AgentMenu(profileId: $profileId)
                if let isolation {
                    IsolationMenu(isolation: isolation, sbxMode: sbxMode, profileId: profileId)
                }
                if let terminal {
                    RunStyleSwitch(terminal: terminal, forcedHeadless: isIsolatedMode)
                }
                Spacer()
                if prompt.count > maxPromptCharacters / 2 {
                    Text("\(prompt.count)/\(maxPromptCharacters)").font(Theme.caption).foregroundStyle(Theme.subtle).monospacedDigit()
                }
                SendButton(ready: canSubmit, busy: model.isLaunching, action: submit)
            }
            .padding(.horizontal, 12).padding(.vertical, 10)
        }
        .background {
            RoundedRectangle(cornerRadius: 22)
                .fill(.ultraThinMaterial)
                .overlay(
                    RoundedRectangle(cornerRadius: 22)
                        .fill(Theme.composer.opacity(colorScheme == .dark ? 0.72 : 0.88))
                )
        }
        .overlay(
            RoundedRectangle(cornerRadius: 22)
                .strokeBorder(
                    editorFocused
                        ? Theme.sky.opacity(0.55)
                        : (colorScheme == .dark ? Color.white.opacity(0.11) : Color.black.opacity(0.07)),
                    lineWidth: editorFocused ? 1.2 : 0.75
                )
        )
        .shadow(
            color: .black.opacity(editorFocused ? (colorScheme == .dark ? 0.45 : 0.14) : (colorScheme == .dark ? 0.30 : 0.08)),
            radius: editorFocused ? 24 : 16,
            y: 8
        )
        .animation(Motion.fade, value: editorFocused)
        .animation(Motion.snappy, value: repositoryIssue)
        .onAppear { editorFocused = true }
    }

    private var hasActiveCustomNeeds: Bool {
        model.draft.preset != "auto_route"
            || !model.draft.customAllowHosts.isEmpty
            || model.draft.pipelineProfileIds.count >= 2
            || model.draft.sbxMode != "direct_mount"
    }

    private var customNeedsBadge: String {
        var parts: [String] = []
        if model.draft.pipelineProfileIds.count >= 2 {
            parts.append("\(model.draft.pipelineProfileIds.count) stages")
        }
        if model.draft.preset != "auto_route" {
            parts.append(model.draft.preset.replacingOccurrences(of: "_", with: " "))
        }
        if !model.draft.customAllowHosts.isEmpty {
            parts.append("+\(model.draft.customAllowHosts.count) hosts")
        }
        if model.draft.sbxMode != "direct_mount" {
            parts.append("clone")
        }
        return parts.joined(separator: " · ")
    }

    private var pipelineBanner: some View {
        HStack(spacing: 6) {
            Image(systemName: "arrow.triangle.turn.up.right.diamond")
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(Theme.accent)
            let names = model.draft.pipelineProfileIds.compactMap { id in
                model.profile(id).map { model.label(for: $0) }
            }
            Text(names.joined(separator: " → "))
                .font(Theme.caption.weight(.medium))
                .lineLimit(1)
            Button {
                withAnimation(Motion.snappy) { model.draft.pipelineProfileIds.removeAll() }
            } label: {
                Image(systemName: "xmark")
                    .font(.system(size: 8.5, weight: .bold))
                    .foregroundStyle(Theme.subtle)
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 3)
        .background(Theme.pill, in: Capsule())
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
        let allowEmptyInteractive = terminal?.wrappedValue == true && !isIsolatedMode && model.draft.pipelineProfileIds.count < 2
        return repository != nil && repositoryIssue == nil
            && profileId.flatMap { model.profile($0) }?.isConnected == true
            && (allowEmptyInteractive || !prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            && prompt.count <= maxPromptCharacters && !model.isLaunching
    }

    private func submit() {
        guard canSubmit else { return }
        Task { await onSubmit() }
    }
}

struct CustomNeedsPopover: View {
    @Environment(AppModel.self) private var model
    @State private var hostInput = ""

    private let presets: [(id: String, title: String)] = [
        ("auto_route", "Auto (Prompt-Aware)"),
        ("safe_read_only", "Safe Read-Only"),
        ("workspace_edit", "Workspace Edit"),
        ("network_sync", "Network Sync"),
        ("full_trusted", "Full Trusted"),
    ]

    var body: some View {
        @Bindable var model = model
        VStack(alignment: .leading, spacing: 14) {
            VStack(alignment: .leading, spacing: 6) {
                Text("Execution Policy Preset")
                    .font(Theme.caption.weight(.semibold))
                    .foregroundStyle(Theme.muted)
                Picker("Preset", selection: $model.draft.preset) {
                    ForEach(presets, id: \.id) { preset in
                        Text(preset.title).tag(preset.id)
                    }
                }
                .labelsHidden()
                .frame(maxWidth: .infinity)
            }

            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("Consecutive Harness Pipeline")
                        .font(Theme.caption.weight(.semibold))
                        .foregroundStyle(Theme.muted)
                    Spacer()
                    if !model.draft.pipelineProfileIds.isEmpty {
                        Button("Reset") { model.draft.pipelineProfileIds.removeAll() }
                            .font(Theme.caption)
                            .buttonStyle(.plain)
                            .foregroundStyle(Theme.accent)
                    }
                }
                if model.connectedProfiles.isEmpty {
                    Text("Connect 2+ harnesses in Settings to chain pipelines.")
                        .font(Theme.caption)
                        .foregroundStyle(Theme.subtle)
                } else {
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(model.connectedProfiles) { profile in
                            let selectedIdx = model.draft.pipelineProfileIds.firstIndex(of: profile.id)
                            Button {
                                withAnimation(Motion.snappy) {
                                    if let idx = selectedIdx {
                                        model.draft.pipelineProfileIds.remove(at: idx)
                                    } else {
                                        model.draft.pipelineProfileIds.append(profile.id)
                                    }
                                }
                            } label: {
                                HStack(spacing: 8) {
                                    Image(systemName: selectedIdx != nil ? "checkmark.circle.fill" : "circle")
                                        .foregroundStyle(selectedIdx != nil ? Theme.accent : Theme.subtle)
                                    Text(model.label(for: profile))
                                        .font(Theme.small)
                                    Spacer()
                                    if let idx = selectedIdx {
                                        Text("Stage \(idx + 1)")
                                            .font(Theme.caption)
                                            .foregroundStyle(Theme.muted)
                                    }
                                }
                                .padding(.horizontal, 8)
                                .padding(.vertical, 4)
                                .background(selectedIdx != nil ? Theme.selected : Theme.surface.opacity(0.4), in: RoundedRectangle(cornerRadius: 6))
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("Custom Allowlisted Hosts")
                    .font(Theme.caption.weight(.semibold))
                    .foregroundStyle(Theme.muted)
                HStack(spacing: 6) {
                    TextField("host:port (e.g. api.github.com:443)", text: $hostInput)
                        .textFieldStyle(.roundedBorder)
                        .font(Theme.small)
                        .onSubmit(addHost)
                    Button("Add", action: addHost)
                        .buttonStyle(.secondaryAction)
                        .disabled(hostInput.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                if !model.draft.customAllowHosts.isEmpty {
                    ScrollView(.horizontal) {
                        HStack(spacing: 6) {
                            ForEach(model.draft.customAllowHosts, id: \.self) { host in
                                HStack(spacing: 4) {
                                    Text(host).font(Theme.monoSmall)
                                    Button {
                                        model.draft.customAllowHosts.removeAll { $0 == host }
                                    } label: {
                                        Image(systemName: "xmark").font(.system(size: 8, weight: .bold))
                                    }
                                    .buttonStyle(.plain)
                                }
                                .padding(.horizontal, 8)
                                .padding(.vertical, 3)
                                .background(Theme.pill, in: Capsule())
                            }
                        }
                    }
                    .scrollIndicators(.never)
                }
            }

            HStack {
                Button("Evaluate Policy") {
                    Task { await model.evaluateDraftPolicy() }
                }
                .buttonStyle(.secondaryAction)
                .disabled(model.draft.prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                Spacer()
                if let preview = model.policyPreview, let iso = preview.recommendedIsolation {
                    Text("Suggested: \(iso)")
                        .font(Theme.caption)
                        .foregroundStyle(Theme.muted)
                }
            }
        }
        .padding(14)
        .frame(width: 340)
    }

    private func addHost() {
        let clean = hostInput.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !clean.isEmpty else { return }
        if !model.draft.customAllowHosts.contains(clean) {
            model.draft.customAllowHosts.append(clean)
        }
        hostInput = ""
    }
}

/// Chat (streaming response, default) or Terminal (agent's interactive PTY).
struct RunStyleSwitch: View {
    @Binding var terminal: Bool
    var forcedHeadless = false
    @State private var hovering = false

    var body: some View {
        let showsTerminal = terminal && !forcedHeadless
        Button {
            guard !forcedHeadless else { return }
            withAnimation(Motion.snappy) { terminal.toggle() }
        } label: {
            HStack(spacing: 5) {
                Image(systemName: showsTerminal ? "terminal" : "text.bubble")
                    .font(.system(size: 10.5, weight: .medium))
                    .foregroundStyle(Theme.muted)
                Text(showsTerminal ? "Terminal" : "Chat")
                    .font(.system(size: 12.5, weight: .medium))
                    .foregroundStyle(Theme.foreground)
            }
            .padding(.horizontal, 10)
            .frame(height: 28)
            .background(Capsule().fill(hovering && !forcedHeadless ? Theme.hover : .clear))
            .contentShape(Capsule())
            .opacity(forcedHeadless ? 0.55 : 1)
        }
        .buttonStyle(.plain)
        .disabled(forcedHeadless)
        .onHover { over in withAnimation(Motion.fade) { hovering = over } }
        .help(forcedHeadless
              ? "Isolated runs stream in Chat view for now; terminals run on this Mac"
              : showsTerminal
                ? "Interactive terminal mode (click to switch to streaming Chat)"
                : "Streaming Chat mode (click to switch to interactive Terminal)")
    }
}
