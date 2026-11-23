import AppKit
import OdessusKit
import SwiftUI

// MARK: - Shell

/// Porcelain shell framing a floating white workspace card: sidebar · card (tabs + view + inspector).
struct ContentView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        @Bindable var model = model
        HStack(spacing: 0) {
            if model.showsSidebar {
                Sidebar()
                    .frame(width: 260)
                    .transition(.move(edge: .leading).combined(with: .opacity))
            }

            HStack(spacing: 0) {
                VStack(spacing: 0) {
                    TabStrip()
                    if case .failed(let message) = model.connection {
                        ConnectionBanner(message: message)
                            .transition(.move(edge: .top).combined(with: .opacity))
                    } else if model.connection == .connected, model.overview?.isReady == false {
                        ControlStoreBanner(reason: model.overview?.reason)
                            .transition(.move(edge: .top).combined(with: .opacity))
                    }
                    Group {
                        switch model.selection {
                        case .newSession: NewSessionView()
                        case .agentScreen: AgentScreenHubView()
                        case .overview: OverviewView()
                        case .approvals: ApprovalsView()
                        case .session(let id): SessionView(sessionId: id)
                        }
                    }
                    .id(model.selection)
                    .transition(.opacity)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(Theme.background)

                if case .session(let id) = model.selection, model.showsInspector {
                    Inspector(sessionId: id)
                        .frame(width: 340)
                        .transition(.move(edge: .trailing).combined(with: .opacity))
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 14))
            .shadow(color: .black.opacity(0.06), radius: 12, y: 3)
            .padding(.top, 8)
            .padding(.trailing, 8)
            .padding(.bottom, 8)
            .padding(.leading, model.showsSidebar ? 0 : 8)
        }
        .animation(Motion.snappy, value: model.showsSidebar)
        .animation(Motion.snappy, value: model.showsInspector)
        .animation(Motion.fade, value: model.selection)
        .animation(Motion.snappy, value: model.connection)
        .font(Theme.body)
        .foregroundStyle(Theme.foreground)
        .ignoresSafeArea(.container, edges: .top)
        .background(Theme.shell)
        .background(WindowChrome())
        .overlay { ToastStack() }
        .sheet(item: $model.sheet) { SheetHost(sheet: $0) }
    }
}

struct ControlStoreBanner: View {
    @Environment(AppModel.self) private var model
    let reason: String?

    var body: some View {
        HStack(spacing: 10) {
            JiggyStatusRing(kind: .blocked, size: 14)
            VStack(alignment: .leading, spacing: 1) {
                Text("PostgreSQL control store is unavailable")
                    .font(Theme.small.weight(.semibold))
                if let reason, !reason.isEmpty, reason != "PostgreSQL control store is unavailable" {
                    Text(reason).font(Theme.caption).foregroundStyle(Theme.muted)
                }
            }
            Spacer()
            Button {
                Task { await model.startControlStore() }
            } label: {
                if model.inFlight.contains("store-start") {
                    ProgressView().controlSize(.small)
                } else {
                    Text("Start PostgreSQL")
                }
            }
            .buttonStyle(.primaryAction)
            .disabled(model.inFlight.contains("store-start"))
            Button("Retry") {
                Task {
                    await model.refresh()
                    await model.loadProfiles()
                }
            }
            .buttonStyle(.secondaryAction)
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 10)
        .background(Theme.amber.opacity(0.08))
    }
}

struct AgentScreenHubView: View {
    @Environment(AppModel.self) private var model
    @State private var pickedSessionId: String?

    var body: some View {
        let all = model.sessions?.sessions ?? []
        let target = pickedSessionId.flatMap { id in all.first { $0.id == id } }
            ?? model.selectedSession
            ?? all.first

        if let session = target {
            VStack(spacing: 0) {
                if all.count > 1 {
                    HStack(spacing: 8) {
                        Text("Inspecting")
                            .font(Theme.caption)
                            .foregroundStyle(Theme.muted)
                        Menu {
                            ForEach(all.prefix(15)) { item in
                                Button {
                                    withAnimation(Motion.snappy) { pickedSessionId = item.id }
                                } label: {
                                    if item.id == session.id {
                                        Label("\(model.title(for: item)) (\(item.shortId))", systemImage: "checkmark")
                                    } else {
                                        Text("\(model.title(for: item)) (\(item.shortId))")
                                    }
                                }
                            }
                        } label: {
                            HStack(spacing: 6) {
                                Text("\(model.title(for: session)) · \(session.shortId)")
                                    .font(Theme.small.weight(.medium))
                                Image(systemName: "chevron.down")
                                    .font(.system(size: 8.5, weight: .bold))
                                    .foregroundStyle(Theme.subtle)
                            }
                            .padding(.horizontal, 10)
                            .padding(.vertical, 4)
                            .background(Theme.surface, in: Capsule())
                        }
                        .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).fixedSize()
                        Spacer()
                        Button("Open Session") {
                            model.selection = .session(session.id)
                        }
                        .buttonStyle(.secondaryAction)
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 8)
                    .background(Theme.surface.opacity(0.45))
                }
                AgentScreenView(session: session)
            }
        } else {
            EmptyState(
                symbol: "cpu",
                title: "No agent runs yet",
                detail: "Launch a conversation from New Conversation to inspect live timeline steps, tool calls, and Merkle node flow."
            )
        }
    }
}

struct ConnectionBanner: View {
    @Environment(AppModel.self) private var model
    let message: String

    var body: some View {
        HStack(spacing: 10) {
            StatusDot(color: .orange)
            Text(message).font(Theme.small).textSelection(.enabled).lineLimit(3)
            Spacer()
            Button("Retry") { Task { await model.connect() } }
                .buttonStyle(.plain)
                .font(Theme.small.weight(.medium))
                .padding(.horizontal, 10).padding(.vertical, 4)
                .background(Theme.surface, in: RoundedRectangle(cornerRadius: 8))
        }
        .padding(.horizontal, 16).padding(.vertical, 10)
        .background(Color.orange.opacity(0.06))
    }
}

struct EmptyState: View {
    let symbol: String
    let title: String
    var detail: String?

    var body: some View {
        VStack(spacing: 8) {
            Image(systemName: symbol).font(.system(size: 20, weight: .light)).foregroundStyle(Theme.subtle)
            Text(title).font(Theme.body.weight(.medium)).foregroundStyle(Theme.muted)
            if let detail {
                Text(detail).font(Theme.small).foregroundStyle(Theme.subtle)
                    .multilineTextAlignment(.center).frame(maxWidth: 340)
                    .textSelection(.enabled)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(24)
    }
}

extension View {
    func card(radius: CGFloat = 14) -> some View {
        background(Theme.surface, in: RoundedRectangle(cornerRadius: radius))
    }
}

// MARK: - Tab strip

struct TabStrip: View {
    @Environment(AppModel.self) private var model
    @Namespace private var underline

    var body: some View {
        HStack(spacing: 2) {
            if !model.showsSidebar {
                Color.clear.frame(width: 70) // traffic lights
                IconButton(symbol: "sidebar.left", help: "Show sidebar (⌃⌘S)") { model.showsSidebar = true }
                IconButton(symbol: "chevron.left", help: "Back") { model.navigateBack() }
                    .disabled(!model.canGoBack)
                    .opacity(model.canGoBack ? 1 : 0.4)
                IconButton(symbol: "chevron.right", help: "Forward") { model.navigateForward() }
                    .disabled(!model.canGoForward)
                    .opacity(model.canGoForward ? 1 : 0.4)
            }
            switch model.selection {
            case .newSession: PageTitle(symbol: "square.and.pencil", title: "New Conversation")
            case .agentScreen: PageTitle(symbol: "cpu", title: "Agent Screen")
            case .overview: PageTitle(symbol: "gauge.with.dots.needle.33percent", title: "Overview")
            case .approvals: PageTitle(symbol: "checkmark.shield", title: "Approvals")
            case .session: EmptyView()
            }
            ScrollView(.horizontal) {
                HStack(spacing: 2) {
                    ForEach(model.openTabs, id: \.self) { id in
                        SessionTab(id: id, underline: underline)
                            .transition(.opacity.combined(with: .scale(scale: 0.92, anchor: .leading)))
                    }
                }
            }
            .scrollIndicators(.never)
            .animation(Motion.snappy, value: model.openTabs)
            Spacer(minLength: 8)
            if case .session(let id) = model.selection, let session = model.session(id) {
                let supportsTerminals = model.isTerminal(session.id) || !(model.panes[session.id]?.isEmpty ?? true)
                let modes: [SessionViewMode] = supportsTerminals ? SessionViewMode.allCases : [.chat, .agentScreen]
                Picker("View Mode", selection: Binding(
                    get: {
                        let current = model.effectiveViewMode(for: session)
                        return (!supportsTerminals && current == .terminals) ? .chat : current
                    },
                    set: { mode in
                        withAnimation(Motion.snappy) { model.sessionViewMode[session.id] = mode }
                        model.followSelectedOutput()
                        Task { await model.refresh() }
                    }
                )) {
                    ForEach(modes) { mode in
                        Text(mode.rawValue).tag(mode)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: supportsTerminals ? 230 : 170)

                if session.isActive {
                    Button {
                        model.sheet = .cancelSession(id)
                    } label: {
                        Label("Stop", systemImage: "stop.fill").labelStyle(.titleAndIcon)
                    }
                    .buttonStyle(.secondaryAction)
                    .disabled(model.inFlight.contains("cancel-\(id)"))
                    .help("Cancel this session")
                    .transition(.opacity)
                }

                IconButton(symbol: "trash", help: "Remove conversation") {
                    Task { await model.deleteSession(sessionId: id) }
                }
                .disabled(model.inFlight.contains("delete-\(id)"))
            }
            IconButton(symbol: model.appearanceMode.symbol,
                       help: "Appearance: \(model.appearanceMode.label) (click to switch)") {
                withAnimation(Motion.fade) { model.appearanceMode = model.appearanceMode.next }
            }
            IconButton(symbol: "arrow.clockwise", help: "Refresh (⌘R)") {
                Task { await model.refresh() }
            }
            .disabled(model.connection != .connected)
            if case .session = model.selection {
                IconButton(symbol: "sidebar.right", help: model.showsInspector ? "Hide changes (⌥⌘I)" : "Show changes (⌥⌘I)") {
                    model.showsInspector.toggle()
                }
            }
        }
        .padding(.horizontal, 10)
        .frame(height: 44)
    }
}

struct PageTitle: View {
    let symbol: String
    let title: String

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: symbol).font(.system(size: 11)).foregroundStyle(Theme.muted)
            Text(title).font(Theme.body.weight(.medium))
        }
        .padding(.horizontal, 8)
    }
}

struct SessionTab: View {
    @Environment(AppModel.self) private var model
    let id: String
    let underline: Namespace.ID
    @State private var hovering = false

    var body: some View {
        let isSelected = model.selection == .session(id)
        let session = model.session(id)
        HStack(spacing: 6) {
            if let session {
                StatusDot(color: StateStyle(session.state).color, pulsing: session.state == "running")
            }
            Text(session.map { title(for: $0) } ?? String(id.prefix(8)))
                .font(Theme.body.weight(isSelected ? .medium : .regular))
                .foregroundStyle(isSelected ? Theme.foreground : Theme.muted)
                .lineLimit(1)
            Button { withAnimation(Motion.snappy) { model.closeTab(id) } } label: {
                Image(systemName: "xmark").font(.system(size: 8, weight: .bold)).foregroundStyle(Theme.subtle)
                    .frame(width: 14, height: 14)
            }
            .buttonStyle(.plain)
            .opacity(hovering || isSelected ? 1 : 0)
        }
        .padding(.leading, 10).padding(.trailing, 6)
        .frame(height: 30)
        .background {
            if isSelected {
                RoundedRectangle(cornerRadius: 8)
                    .fill(Theme.surface)
                    .matchedGeometryEffect(id: "underline", in: underline)
            } else if hovering {
                RoundedRectangle(cornerRadius: 8)
                    .fill(Theme.hover.opacity(0.6))
            }
        }
        .contentShape(RoundedRectangle(cornerRadius: 8))
        .onTapGesture { withAnimation(Motion.snappy) { model.selection = .session(id) } }
        .onHover { over in withAnimation(Motion.fade) { hovering = over } }
        .frame(maxWidth: 200)
    }

    private func title(for session: ManagedSession) -> String {
        let title = model.title(for: session)
        return title.count > 28 ? String(title.prefix(27)) + "…" : title
    }
}

// MARK: - Sidebar

struct Sidebar: View {
    @Environment(AppModel.self) private var model
    @State private var collapsed: Set<String> = []
    @State private var showsSearch = false

    var body: some View {
        @Bindable var model = model
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 4) {
                Color.clear.frame(width: 68) // macOS traffic lights clearance
                IconButton(symbol: "sidebar.left", help: "Hide sidebar (⌃⌘S)") { model.showsSidebar = false }
                Spacer(minLength: 4)
                IconButton(symbol: "chevron.left", help: "Back") { model.navigateBack() }
                    .disabled(!model.canGoBack)
                    .opacity(model.canGoBack ? 1 : 0.4)
                IconButton(symbol: "chevron.right", help: "Forward") { model.navigateForward() }
                    .disabled(!model.canGoForward)
                    .opacity(model.canGoForward ? 1 : 0.4)
                IconButton(symbol: "magnifyingglass", help: "Filter conversations") {
                    withAnimation(Motion.snappy) {
                        showsSearch.toggle()
                        if !showsSearch { model.sidebarSearch = "" }
                    }
                }
            }
            .padding(.horizontal, 8)
            .frame(height: 44)

            if showsSearch {
                HStack(spacing: 6) {
                    Image(systemName: "magnifyingglass").font(.system(size: 11)).foregroundStyle(Theme.subtle)
                    TextField("Search conversations…", text: $model.sidebarSearch)
                        .textFieldStyle(.plain)
                        .font(Theme.small)
                    if !model.sidebarSearch.isEmpty {
                        Button { model.sidebarSearch = "" } label: {
                            Image(systemName: "xmark.circle.fill").font(.system(size: 11)).foregroundStyle(Theme.subtle)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.horizontal, 9)
                .frame(height: 28)
                .background(Theme.surface, in: RoundedRectangle(cornerRadius: 8))
                .padding(.horizontal, 10)
                .padding(.bottom, 8)
                .transition(.move(edge: .top).combined(with: .opacity))
            }

            VStack(alignment: .leading, spacing: 1) {
                NewSessionRow()
                NavRow(symbol: "cpu", title: "Agent Screen", selection: .agentScreen)
                NavRow(symbol: "gauge.with.dots.needle.33percent", title: "Overview", selection: .overview)
                NavRow(symbol: "checkmark.shield", title: "Approvals", selection: .approvals,
                       count: model.overview?.pendingApprovals ?? 0)
            }
            .padding(.horizontal, 8)
            .padding(.bottom, 10)

            ScrollView {
                VStack(alignment: .leading, spacing: 1) {
                    if !model.pinnedSessions.isEmpty {
                        SectionLabel("Pinned Conversations").padding(.top, 12)
                        ForEach(model.pinnedSessions) { session in
                            SessionRow(session: session, showProjectSubtitle: true)
                                .transition(.opacity)
                        }
                    }

                    SectionLabel("Projects").padding(.top, 12)
                    if model.filteredProjects.isEmpty {
                        Text(sessionsPlaceholder)
                            .font(Theme.small).foregroundStyle(Theme.subtle)
                            .padding(.horizontal, 10).padding(.vertical, 6)
                    }
                    ForEach(model.filteredProjects) { project in
                        ProjectRow(project: project, isCollapsed: collapsed.contains(project.id)) {
                            withAnimation(Motion.snappy) {
                                if collapsed.contains(project.id) { collapsed.remove(project.id) } else { collapsed.insert(project.id) }
                            }
                        } newSession: {
                            model.startNewSession(repository: project.repository)
                        }
                        if !collapsed.contains(project.id) {
                            ForEach(project.sessions) { session in
                                SessionRow(session: session)
                                    .transition(.opacity.combined(with: .move(edge: .top)))
                            }
                        }
                    }
                }
                .animation(Motion.snappy, value: model.sessions?.sessions?.map(\.id))
                .animation(Motion.snappy, value: model.sessions?.sessions?.map(\.state))
                .animation(Motion.snappy, value: model.pinnedSessionIds)
                .padding(.horizontal, 8)
                .padding(.bottom, 12)
            }
            .scrollIndicators(.never)

            BackendFooter()
        }
        .background(Theme.sidebar)
    }

    private var sessionsPlaceholder: String {
        if !model.sidebarSearch.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return "No matching conversations"
        }
        if let document = model.sessions, document.status != "ready" { return "Unavailable" }
        return model.sessions == nil ? "Loading…" : "No conversations yet"
    }
}

struct SectionLabel: View {
    let text: String
    init(_ text: String) { self.text = text }

    var body: some View {
        Text(text)
            .font(Theme.small)
            .foregroundStyle(Theme.subtle)
            .padding(.horizontal, 10)
            .padding(.bottom, 4)
    }
}

struct NavRow: View {
    @Environment(AppModel.self) private var model
    let symbol: String
    let title: String
    let selection: Selection
    var count = 0

    var body: some View {
        let isSelected = model.selection == selection
        Button { withAnimation(Motion.snappy) { model.selection = selection } } label: {
            HStack(spacing: 8) {
                Image(systemName: symbol).font(.system(size: 12)).frame(width: 16)
                    .foregroundStyle(isSelected ? Theme.foreground : Theme.muted)
                Text(title)
                Spacer()
                if count > 0 {
                    Text("\(count)").font(Theme.caption.weight(.medium)).monospacedDigit()
                        .foregroundStyle(.orange)
                        .padding(.horizontal, 6).padding(.vertical, 1)
                        .background(Color.orange.opacity(0.12), in: Capsule())
                }
            }
            .padding(.horizontal, 10)
            .frame(height: 30)
        }
        .buttonStyle(RowButtonStyle(isSelected: isSelected))
    }
}

struct ProjectRow: View {
    let project: Project
    let isCollapsed: Bool
    let toggle: () -> Void
    let newSession: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: toggle) {
            HStack(spacing: 6) {
                Image(systemName: "chevron.right")
                    .font(.system(size: 8, weight: .bold))
                    .rotationEffect(.degrees(isCollapsed ? 0 : 90))
                    .foregroundStyle(Theme.subtle)
                    .frame(width: 10)
                Text(project.name).font(Theme.body.weight(.semibold)).lineLimit(1)
                Spacer()
                if hovering {
                    Button(action: newSession) {
                        Image(systemName: "plus").font(.system(size: 10, weight: .semibold)).foregroundStyle(Theme.muted)
                            .frame(width: 18, height: 18)
                            .background(RoundedRectangle(cornerRadius: 4).fill(Theme.selected))
                    }
                    .buttonStyle(.plain)
                    .help("New session in \(project.name)")
                    .transition(.opacity)
                } else {
                    Text("\(project.sessions.count)").font(Theme.caption).foregroundStyle(Theme.subtle).monospacedDigit()
                        .transition(.opacity)
                }
            }
            .padding(.horizontal, 8)
            .frame(height: 30)
        }
        .buttonStyle(RowButtonStyle())
        .onHover { over in withAnimation(Motion.fade) { hovering = over } }
        .help(project.repository)
    }
}

struct NewSessionRow: View {
    @Environment(AppModel.self) private var model
    @State private var hovering = false

    var body: some View {
        let isSelected = model.selection == .newSession
        Button { model.startNewSession() } label: {
            HStack(spacing: 8) {
                Image(systemName: "plus").font(.system(size: 12, weight: .semibold)).frame(width: 16)
                Text("New Conversation").font(Theme.body.weight(.medium))
                Spacer()
                Text("⌘N").font(Theme.caption).foregroundStyle(Theme.subtle)
            }
            .padding(.horizontal, 10)
            .frame(height: 34)
            .background(RoundedRectangle(cornerRadius: 9).fill(isSelected ? Theme.selected : hovering ? Theme.hover : Theme.surface))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { over in withAnimation(Motion.fade) { hovering = over } }
        .padding(.bottom, 6)
    }
}

struct SessionRow: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession
    var showProjectSubtitle: Bool = false
    @State private var hovering = false

    var body: some View {
        let isSelected = model.selection == .session(session.id)
        let changes = model.evidence[session.id]?.changes
        Button { withAnimation(Motion.snappy) { model.selection = .session(session.id) } } label: {
            HStack(spacing: 9) {
                JiggyStatusRing(kind: .init(sessionState: session.state), size: 12)
                    .frame(width: 16)
                VStack(alignment: .leading, spacing: 1) {
                    Text(model.title(for: session))
                        .lineLimit(1)
                        .foregroundStyle(isSelected || session.isActive ? Theme.foreground : Theme.foreground.opacity(0.85))
                    if showProjectSubtitle {
                        Text(Project(repository: session.repository, sessions: []).name)
                            .font(Theme.caption)
                            .foregroundStyle(Theme.subtle)
                            .lineLimit(1)
                    }
                }
                Spacer(minLength: 6)
                if let changes, changes.count > 0, !hovering {
                    DiffBadge(added: changes.added.count + changes.modified.count, removed: changes.removed.count)
                }
                trailing
            }
            .padding(.leading, 12).padding(.trailing, 8)
            .frame(height: showProjectSubtitle ? 42 : 32)
        }
        .buttonStyle(RowButtonStyle(isSelected: isSelected))
        .onHover { over in withAnimation(Motion.fade) { hovering = over } }
        .contextMenu {
            Button("Open") { model.selection = .session(session.id) }
            Button(model.isPinned(session.id) ? "Unpin Conversation" : "Pin Conversation") {
                model.togglePin(session.id)
            }
            if session.isActive { Button("Stop…") { model.sheet = .cancelSession(session.id) } }
            Divider()
            Button("Remove Conversation", role: .destructive) {
                Task { await model.deleteSession(sessionId: session.id) }
            }
        }
        .help(help)
    }

    @ViewBuilder private var trailing: some View {
        if hovering {
            Menu {
                Button("Open") { model.selection = .session(session.id) }
                Button(model.isPinned(session.id) ? "Unpin Conversation" : "Pin Conversation") {
                    model.togglePin(session.id)
                }
                if session.isActive { Button("Stop…") { model.sheet = .cancelSession(session.id) } }
                Divider()
                Button("Reveal Evidence in Finder") {
                    NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: session.evidenceDirectory)])
                }
                Button("Copy Session ID") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(session.id, forType: .string)
                }
                if model.openTabs.contains(session.id) {
                    Button("Close Tab") { model.closeTab(session.id) }
                }
                Divider()
                Button("Remove Conversation", role: .destructive) {
                    Task { await model.deleteSession(sessionId: session.id) }
                }
            } label: {
                Image(systemName: "ellipsis").font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.muted)
                    .frame(width: 22, height: 22).contentShape(Rectangle())
            }
            .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).fixedSize()
            .transition(.opacity)
        } else if session.isActive {
            StatusDot(color: StateStyle(session.state).color, pulsing: session.state == "running")
                .transition(.opacity)
        } else if ["failed", "cancelled", "expired"].contains(session.state) {
            HStack(spacing: 5) {
                Circle().fill(StateStyle(session.state).color.opacity(0.85)).frame(width: 5, height: 5)
                age
            }
        } else {
            age
        }
    }

    @ViewBuilder private var age: some View {
        if let date = session.createdDate {
            Text(Self.short(since: date)).font(Theme.caption).foregroundStyle(Theme.subtle).monospacedDigit()
        }
    }

    private var icon: String {
        if session.isIsolated { return "shippingbox" }
        if model.isTerminal(session.id) { return "terminal" }
        return "text.bubble"
    }

    private var help: String {
        let agent = model.profile(session.profileId).map(model.label(for:)) ?? "agent"
        return "\(agent) · \(StateStyle(session.state).title) · \(Theme.displayMode(session.isolationMode))"
    }

    static func short(since date: Date) -> String {
        let seconds = max(0, Int(Date().timeIntervalSince(date)))
        switch seconds {
        case ..<60: return "now"
        case ..<3600: return "\(seconds / 60)m"
        case ..<86_400: return "\(seconds / 3600)h"
        case ..<604_800: return "\(seconds / 86_400)d"
        default: return "\(seconds / 604_800)w"
        }
    }
}

/// Footer: who you are, whether isolation is available, and settings.
struct BackendFooter: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        HStack(spacing: 10) {
            Text(initial)
                .font(.system(size: 12, weight: .semibold))
                .foregroundStyle(Theme.background)
                .frame(width: 26, height: 26)
                .background(Circle().fill(Theme.foreground.opacity(0.85)))
            VStack(alignment: .leading, spacing: 1) {
                Text(name).font(Theme.body.weight(.medium)).lineLimit(1)
                Text(connectionText).font(Theme.caption).foregroundStyle(Theme.subtle).lineLimit(1)
            }
            Spacer(minLength: 4)
            RuntimeChip()
            if model.trustedHostAcknowledged {
                Image(systemName: "lock.open.fill").font(.system(size: 10)).foregroundStyle(.orange)
                    .help("Trusted-host launches allowed until Odessus quits (revoke in Settings)")
            }
            IconButton(symbol: model.appearanceMode.symbol,
                       help: "Appearance: \(model.appearanceMode.label)") {
                withAnimation(Motion.fade) { model.appearanceMode = model.appearanceMode.next }
            }
            IconButton(symbol: "gearshape", help: "Settings (⌘,)") { SettingsOpener.open() }
        }
        .padding(.leading, 14).padding(.trailing, 8)
        .frame(height: 52)
    }

    private var name: String {
        NSFullUserName().split(separator: " ").first.map(String.init) ?? NSUserName()
    }

    private var initial: String { String(name.prefix(1)).uppercased() }

    private var connectionText: String {
        switch model.connection {
        case .connecting: "Connecting…"
        case .failed: "Control plane disconnected"
        case .connected: model.overview?.isReady == false ? "Control store unavailable" : "Local control plane"
        }
    }
}

/// Container runtime status; click to start it when it's stopped.
struct RuntimeChip: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let info = model.runtime
        let ready = info?.available == true
        Button {
            if !ready, info?.startable != nil { Task { await model.startContainerRuntime() } }
        } label: {
            HStack(spacing: 5) {
                Circle().fill(ready ? Color.green : Theme.subtle).frame(width: 6, height: 6)
                Text(ready ? "Docker" : "Docker off").font(Theme.caption.weight(.medium))
                    .foregroundStyle(ready ? Theme.muted : Theme.subtle)
            }
            .padding(.horizontal, 8).frame(height: 22)
            .background(Capsule().fill(Theme.pill))
        }
        .buttonStyle(.plain)
        .help(help)
    }

    private var help: String {
        guard let info = model.runtime else { return "Checking the container runtime…" }
        if info.available == true {
            return "Isolation available: \([info.kind, info.version].compactMap { $0 }.joined(separator: " "))"
        }
        if let app = info.startable { return "Docker isn't running — click to start \(app)" }
        return "No container runtime: install OrbStack or Docker Desktop for isolated runs"
    }
}

// MARK: - Home

struct OverviewView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        if let overview = model.overview {
            if overview.isReady {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        StartCard()
                        HStack(spacing: 12) {
                            Metric(title: "Active sessions", value: "\(overview.activeSessions ?? 0)", suffix: "of \(overview.maxSessions ?? 0)")
                                .card(radius: 16)
                            Metric(title: "Pending approvals", value: "\(overview.pendingApprovals ?? 0)",
                                   tint: (overview.pendingApprovals ?? 0) > 0 ? .orange : nil)
                                .card(radius: 16)
                            Metric(title: "Extensions", value: "\(overview.extensions ?? 0)")
                                .card(radius: 16)
                        }
                        if let backend = overview.hostBackend { BackendPanel(backend: backend) }
                        if let updated = model.lastUpdated {
                            Text("Updated \(updated.formatted(date: .omitted, time: .standard))")
                                .font(Theme.caption).foregroundStyle(Theme.subtle)
                        }
                    }
                    .padding(24)
                    .frame(maxWidth: 760, alignment: .leading)
                    .frame(maxWidth: .infinity)
                }
            } else {
                EmptyState(symbol: "externaldrive.badge.xmark", title: "Control plane unavailable",
                           detail: overview.reason ?? "The control store is unavailable.")
            }
        } else if model.connection == .connecting {
            EmptyState(symbol: "circle.dotted", title: "Connecting to the control plane…")
        } else {
            EmptyState(symbol: "bolt.horizontal.circle", title: "Not connected")
        }
    }
}

struct Metric: View {
    let title: String
    let value: String
    var suffix: String?
    var tint: Color?

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(Theme.small).foregroundStyle(Theme.muted)
            HStack(alignment: .firstTextBaseline, spacing: 5) {
                Text(value).font(.system(size: 22, weight: .semibold)).monospacedDigit()
                    .foregroundStyle(tint ?? Theme.foreground)
                if let suffix { Text(suffix).font(Theme.small).foregroundStyle(Theme.subtle) }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct BackendPanel: View {
    let backend: HostBackend

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                Text("Local isolation backend").font(Theme.body.weight(.semibold))
                Spacer()
                StatusDot(color: backend.ready == true ? .green : .orange)
                Text(backend.ready == true ? "Ready" : "Not ready").font(Theme.small).foregroundStyle(Theme.muted)
            }
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 8) {
                    if let mode = backend.mode {
                        // A configured-but-unready backend isolates nothing yet: no green lock.
                        if backend.ready == true {
                            IsolationBadge(mode: mode)
                        } else {
                            Text(Theme.displayMode(mode) + " · unavailable")
                                .font(Theme.small).foregroundStyle(Theme.muted)
                        }
                    }
                    Text([backend.hostSystem, backend.architecture].compactMap { $0 }.joined(separator: " · "))
                        .font(Theme.small).foregroundStyle(Theme.subtle)
                }
                ForEach(backend.issues, id: \.self) { issue in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text("–").foregroundStyle(Theme.subtle)
                        Text(issue).font(Theme.small).foregroundStyle(Theme.muted).textSelection(.enabled)
                    }
                }
            }
        }
        .padding(18)
        .card(radius: 16)
    }
}

// MARK: - Approvals

struct ApprovalsView: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        if let document = model.approvals, document.status != "ready" {
            EmptyState(symbol: "externaldrive.badge.xmark", title: "Approvals unavailable",
                       detail: document.reason ?? "Approvals are unavailable.")
        } else if let approvals = model.approvals?.approvals, !approvals.isEmpty {
            ScrollView {
                VStack(spacing: 12) {
                    ForEach(approvals) { BeautifulApprovalCard(approval: $0) }
                    Text("Each decision is one-use, scoped to its session, and recorded with your reason.")
                        .font(Theme.caption).foregroundStyle(Theme.subtle)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .padding(24)
                .frame(maxWidth: 760)
                .frame(maxWidth: .infinity)
            }
        } else {
            EmptyState(symbol: "checkmark.shield", title: "No pending approvals")
        }
    }
}

struct ApprovalCard: View {
    @Environment(AppModel.self) private var model
    let approval: Approval

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                StatusDot(color: .orange)
                Text(approval.requestingAgent).font(Theme.body.weight(.medium))
                Text(approval.capability).font(Theme.monoSmall)
                    .padding(.horizontal, 6).padding(.vertical, 2)
                    .background(Theme.surface, in: RoundedRectangle(cornerRadius: 4))
                Spacer()
                Text("expires \(approval.expiresAt)").font(Theme.caption).foregroundStyle(Theme.subtle)
            }
            Text(approval.justification).textSelection(.enabled)
            if !approval.scope.isEmpty {
                Text(scopeText).font(Theme.monoSmall).foregroundStyle(Theme.muted)
                    .textSelection(.enabled).lineLimit(4)
            }
            HStack(spacing: 8) {
                Button { model.selection = .session(approval.sessionId) } label: {
                    Text("Session \(String(approval.sessionId.prefix(8))) →").font(Theme.caption)
                        .foregroundStyle(Theme.muted)
                }
                .buttonStyle(.plain)
                Spacer()
                if model.inFlight.contains("approval-\(approval.id)") {
                    ProgressView().controlSize(.small)
                } else {
                    Button("Deny") { model.sheet = .decideApproval(approval, .deny) }
                        .buttonStyle(.secondaryAction)
                    Button("Approve…") { model.sheet = .decideApproval(approval, .approve) }
                        .buttonStyle(.primaryAction)
                }
            }
        }
        .padding(14)
        .card()
    }

    private var scopeText: String {
        approval.scope.keys.sorted().map { key in "\(key): \(render(approval.scope[key]!))" }.joined(separator: "\n")
    }

    private func render(_ value: JSONValue) -> String {
        switch value {
        case .null: "null"
        case .bool(let b): b ? "true" : "false"
        case .number(let n): n.rounded() == n ? String(Int(n)) : String(n)
        case .string(let s): s
        case .array(let items): items.map(render).joined(separator: ", ")
        case .object(let object): "{" + object.keys.sorted().map { "\($0): \(render(object[$0]!))" }.joined(separator: ", ") + "}"
        }
    }
}

// MARK: - Session (centre)

struct SessionView: View {
    @Environment(AppModel.self) private var model
    let sessionId: String

    var body: some View {
        if let session = model.session(sessionId) {
            switch model.effectiveViewMode(for: session) {
            case .agentScreen:
                AgentScreenView(session: session)
            case .terminals:
                TerminalSessionView(session: session)
            case .chat:
                VStack(spacing: 0) {
                    Transcript(session: session, output: model.outputs[session.id], evidence: model.evidence[session.id])
                    Composer(session: session)
                }
            }
        } else {
            EmptyState(symbol: "questionmark.circle", title: "Session not found",
                       detail: "It may have been removed, or the session list has not loaded yet.")
        }
    }
}

struct Transcript: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession
    let output: SessionOutput?
    let evidence: SessionEvidence?
    @State private var showsRaw = false
    @State private var showsSteps = false
    @State private var showsRawTranscript = true

    var body: some View {
        let steps = SessionSteps.derive(
            state: session.state,
            outputComplete: output?.complete ?? false,
            hasOutput: !(output?.isEmpty ?? true),
            changedFiles: evidence?.changes?.count,
            gitBranch: evidence?.gitContext?.headBranch,
            originalChanges: evidence?.sourceChanges?.count
        )
        let progress = SessionSteps.progress(steps)

        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 14) {
                    if let prompt = model.launchedPrompts[session.id] {
                        BeautifulUserBubble(text: prompt)
                    }
                    if let changed = evidence?.sourceChanges, !changed.isEmpty {
                        OriginalChangedNotice(paths: changed)
                    }
                    HStack(spacing: 10) {
                        JiggyStatusRing(kind: .init(sessionState: session.state), size: 12)
                        Text("\(model.profile(session.profileId).map { model.label(for: $0) } ?? "Agent") · \(Theme.displayMode(session.isolationMode))")
                            .font(Theme.caption.weight(.medium))
                            .foregroundStyle(Theme.muted)
                        Button {
                            withAnimation(Motion.snappy) { showsSteps.toggle() }
                        } label: {
                            HStack(spacing: 4) {
                                Text("Steps \(progress.done)/\(progress.total)")
                                    .monospacedDigit()
                                Image(systemName: "chevron.right")
                                    .font(.system(size: 8, weight: .bold))
                                    .rotationEffect(.degrees(showsSteps ? 90 : 0))
                            }
                            .font(Theme.caption.weight(.medium))
                            .foregroundStyle(Theme.muted)
                            .padding(.horizontal, 8)
                            .padding(.vertical, 3)
                            .background(Theme.pill, in: Capsule())
                        }
                        .buttonStyle(.plain)
                        Spacer()
                        if let output, !output.isEmpty {
                            Button(showsRaw ? "Readable" : "Raw") {
                                withAnimation(Motion.fade) { showsRaw.toggle() }
                            }
                            .buttonStyle(.plain).font(Theme.caption).foregroundStyle(Theme.muted)
                        }
                    }
                    if showsSteps {
                        TaskList(label: "Session \(session.shortId)", steps: steps)
                            .transition(.opacity.combined(with: .move(edge: .top)))
                    }
                    if output?.droppedLocally == true || output?.truncated == true {
                        MetaLine(symbol: "scissors", text: output?.truncated == true
                                 ? "Output was truncated by the control plane."
                                 : "Earlier output was dropped to keep the view bounded.")
                    }
                    if let output, !output.isEmpty {
                        let isPureTerminalRaw = model.isTerminal(session.id)
                            && !output.stream.events.isEmpty
                            && output.stream.events.allSatisfy { if case .raw = $0 { return true } else { return false } }
                        if showsRaw {
                            ForEach(output.chunks) { OutputBlock(chunk: $0) }
                        } else if isPureTerminalRaw {
                            HStack(spacing: 12) {
                                JiggyStatusRing(kind: .init(sessionState: session.state), size: 14)
                                Text(session.isActive ? "Interactive Terminal session" : "Interactive Terminal session · ended")
                                    .font(Theme.small)
                                    .foregroundStyle(Theme.muted)
                                Spacer()
                                Button("Open Terminal") {
                                    withAnimation(Motion.snappy) {
                                        model.sessionViewMode[session.id] = .terminals
                                    }
                                }
                                .buttonStyle(.secondaryAction)
                            }
                            .padding(14)
                            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 14))

                            Button {
                                withAnimation(Motion.snappy) { showsRawTranscript.toggle() }
                            } label: {
                                HStack(spacing: 5) {
                                    Image(systemName: "chevron.right")
                                        .font(.system(size: 8.5, weight: .bold))
                                        .rotationEffect(.degrees(showsRawTranscript ? 90 : 0))
                                    Text(showsRawTranscript ? "Hide terminal transcript" : "Show terminal transcript")
                                }
                                .font(Theme.caption.weight(.medium))
                                .foregroundStyle(Theme.muted)
                            }
                            .buttonStyle(.plain)

                            if showsRawTranscript {
                                VStack(alignment: .leading, spacing: 6) {
                                    ForEach(Array(output.stream.events.enumerated()), id: \.offset) { index, event in
                                        StreamEventView(event: event, live: session.isActive && index == output.stream.events.count - 1)
                                    }
                                }
                                .padding(12)
                                .background(Theme.surface, in: RoundedRectangle(cornerRadius: 12))
                                .transition(.opacity.combined(with: .move(edge: .top)))
                            }
                        } else {
                            ForEach(Array(output.stream.events.enumerated()), id: \.offset) { index, event in
                                StreamEventView(event: event, live: session.isActive && index == output.stream.events.count - 1)
                                    .transition(.opacity.combined(with: .move(edge: .bottom)))
                            }
                            if output.stream.unrecognized > 0 {
                                MetaLine(symbol: "ellipsis.curlybraces", text: "\(output.stream.unrecognized) agent events not shown · Raw output has everything")
                            }
                            let stderr = output.stderrText
                            if !stderr.isEmpty {
                                DiagnosticsBlock(text: stderr)
                            }
                        }
                    } else if output?.reason == nil {
                        if model.isTerminal(session.id) {
                            HStack(spacing: 12) {
                                JiggyStatusRing(kind: .init(sessionState: session.state), size: 14)
                                Text(session.isActive ? "Running in interactive Terminal mode." : "Ran in interactive Terminal mode.")
                                    .font(Theme.small)
                                    .foregroundStyle(Theme.muted)
                                Spacer()
                                Button("Open Terminal") {
                                    withAnimation(Motion.snappy) {
                                        model.sessionViewMode[session.id] = .terminals
                                    }
                                }
                                .buttonStyle(.secondaryAction)
                            }
                            .padding(14)
                            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 14))
                        } else if session.isActive {
                            WorkingIndicator()
                        } else {
                            MetaLine(symbol: "ellipsis", text: "No output captured.")
                        }
                    }
                    if let reason = output?.reason {
                        MetaLine(symbol: "exclamationmark.circle", text: reason, color: .orange)
                    }
                    if session.isActive, let output, !output.isEmpty {
                        WorkingIndicator()
                    }
                    Color.clear.frame(height: 1).id("bottom")
                }
                .animation(Motion.snappy, value: output?.stream.events.count)
                .padding(.horizontal, 28)
                .padding(.vertical, 24)
                .frame(maxWidth: 820, alignment: .leading)
                .frame(maxWidth: .infinity)
            }
            .onChange(of: output?.chunks.last?.text.count) {
                withAnimation(Motion.snappy) { proxy.scrollTo("bottom", anchor: .bottom) }
            }
            .onAppear { proxy.scrollTo("bottom", anchor: .bottom) }
        }
    }
}

struct PromptBubble: View {
    let text: String
    var body: some View {
        HStack {
            Spacer(minLength: 80)
            Text(text)
                .font(.system(size: 14))
                .textSelection(.enabled)
                .padding(.horizontal, 14).padding(.vertical, 10)
                .background(Theme.surface, in: RoundedRectangle(cornerRadius: 12))
        }
    }
}

/// Shown while the agent is running: a quiet, breathing three-dot line.
struct WorkingIndicator: View {
    @State private var phase = 0.0
    var body: some View {
        HStack(spacing: 4) {
            ForEach(0..<3) { index in
                Circle().fill(Theme.muted).frame(width: 5, height: 5)
                    .opacity(0.25 + 0.75 * max(0, sin(phase + Double(index) * 0.8)))
            }
            Text("Working").font(Theme.small).foregroundStyle(Theme.muted).padding(.leading, 4)
        }
        .onAppear {
            withAnimation(.linear(duration: 1.2).repeatForever(autoreverses: false)) { phase = .pi * 2 }
        }
    }
}

struct StreamEventView: View {
    let event: StreamEvent
    var live = false

    var body: some View {
        switch event {
        case .text(let text):
            BeautifulStreamingMarkdown(text: text, live: live)
        case .thinking(let text):
            BeautifulThinkingCard(text: text, live: live)
        case .tool(let name, let detail):
            BeautifulToolCallRow(name: name, detail: detail)
        case .toolResult(let text, let isError):
            if !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                BeautifulToolCallRow(
                    name: isError ? "Tool error" : "Tool result",
                    detail: text.split(separator: "\n").first.map(String.init) ?? "Output",
                    resultText: text,
                    isError: isError
                )
                .padding(.leading, 18)
            }
        case .status(let text):
            MetaLine(symbol: "circle.dashed", text: text)
        case .error(let text):
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.red).font(.system(size: 11))
                Text(text).font(Theme.small).textSelection(.enabled)
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.red.opacity(0.06), in: RoundedRectangle(cornerRadius: 8))
        case .raw(let text):
            let cleaned = ANSIScrubber.clean(text).trimmingCharacters(in: .newlines)
            if !cleaned.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                Text(cleaned)
                    .font(Theme.monoSmall).lineSpacing(3).textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private func icon(for tool: String) -> String {
        let name = tool.lowercased()
        if name.contains("bash") || name.contains("shell") || name.contains("command") { return "terminal" }
        if name.contains("edit") || name.contains("write") || name.contains("patch") { return "pencil" }
        if name.contains("read") || name.contains("view") { return "doc.text" }
        if name.contains("search") || name.contains("grep") || name.contains("glob") || name.contains("find") { return "magnifyingglass" }
        if name.contains("web") || name.contains("fetch") { return "globe" }
        return "wrench.and.screwdriver"
    }
}

/// Agent prose, rendered as inline Markdown with a caret while it streams.
struct MarkdownText: View {
    let text: String
    var live = false

    var body: some View {
        if live {
            TimelineView(.periodic(from: .now, by: 0.55)) { context in
                let on = Int(context.date.timeIntervalSinceReferenceDate / 0.55) % 2 == 0
                rendered(caret: on ? " ▍" : "  ")
            }
        } else {
            rendered(caret: "")
        }
    }

    private func rendered(caret: String) -> some View {
        let attributed = (try? AttributedString(
            markdown: text,
            options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        )) ?? AttributedString(text)
        return (Text(attributed) + Text(caret).foregroundColor(Theme.muted))
            .font(.system(size: 14))
            .lineSpacing(4)
            .textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct Disclosure: View {
    let title: String
    let symbol: String
    let text: String
    var tint: Color = Theme.muted
    var mono = false
    @State private var expanded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button {
                withAnimation(Motion.snappy) { expanded.toggle() }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "chevron.right").font(.system(size: 8, weight: .bold))
                        .rotationEffect(.degrees(expanded ? 90 : 0))
                    Image(systemName: symbol).font(.system(size: 10))
                    Text(title).font(Theme.caption.weight(.medium))
                    if !expanded {
                        Text(text.split(separator: "\n").first.map(String.init) ?? "")
                            .font(Theme.caption).lineLimit(1)
                            .foregroundStyle(Theme.subtle)
                    }
                }
                .foregroundStyle(tint)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if expanded {
                Text(text.trimmingCharacters(in: .newlines))
                    .font(mono ? Theme.monoSmall : Theme.small)
                    .foregroundStyle(Theme.muted)
                    .textSelection(.enabled)
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Theme.surface.opacity(0.5), in: RoundedRectangle(cornerRadius: 8))
                    .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
    }
}

/// Agent stderr: diagnostics, warnings, permission notices. Shown, not hidden.
struct DiagnosticsBlock: View {
    let text: String
    var body: some View {
        Disclosure(title: "Agent diagnostics (stderr)", symbol: "text.alignleft",
                   text: text, tint: .orange, mono: true)
    }
}

struct MetaLine: View {
    let symbol: String
    let text: String
    var color: Color = Theme.subtle

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: symbol).font(.system(size: 10))
            Text(text).font(Theme.small).textSelection(.enabled)
        }
        .foregroundStyle(color)
    }
}

struct OutputBlock: View {
    let chunk: SessionOutput.Chunk

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if chunk.stream == .stderr {
                Text("stderr").font(Theme.caption).foregroundStyle(.red.opacity(0.8))
            }
            Text(chunk.text.trimmingCharacters(in: .newlines))
                .font(Theme.mono)
                .lineSpacing(3)
                .foregroundStyle(chunk.stream == .stderr ? Theme.muted : Theme.foreground)
                .textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(chunk.stream == .stderr ? 10 : 0)
        .background {
            if chunk.stream == .stderr {
                RoundedRectangle(cornerRadius: 8).fill(Color.red.opacity(0.05))
                    .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Color.red.opacity(0.12)))
            }
        }
    }
}

/// Native port of the prompt-composer design: a soft card with a prompt area
/// and a row of pill controls. Only controls backed by something real are
/// shown; the control plane cannot message a running session yet, so the
/// prompt area and send button stay disabled instead of pretending.
struct Composer: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession
    @State private var profileId: String?
    @State private var prompt = ""
    @State private var repository: String?
    @State private var terminal = false
    @State private var isolation = "trusted_host"
    @State private var sbxMode = "direct_mount"

    var body: some View {
        HarnessComposer(
            repository: $repository,
            profileId: $profileId,
            prompt: $prompt,
            placeholder: "Reply or run a follow-up in \(Project(repository: session.repository, sessions: []).name)…",
            showsProject: false,
            evidenceDirectory: session.evidenceDirectory,
            terminal: $terminal,
            isolation: $isolation,
            sbxMode: $sbxMode,
            onSubmit: send
        )
        .padding(.horizontal, 20).padding(.bottom, 16).padding(.top, 4)
        .frame(maxWidth: 820 + 40)
        .frame(maxWidth: .infinity)
        .onAppear {
            repository = session.repository
            terminal = model.isTerminal(session.id)
            if session.isolationMode == "docker" || session.isolationMode == "docker_sandbox" {
                isolation = session.isolationMode
            } else {
                isolation = "trusted_host"
            }
            // Same harness by default; switch it from the agent pill.
            profileId = model.profile(session.profileId)?.isConnected == true
                ? session.profileId : model.connectedProfiles.first?.id
        }
    }

    private func send() async {
        guard let profileId, let repository else { return }
        let request = LaunchRequest(
            profileId: profileId,
            repository: repository,
            prompt: prompt.trimmingCharacters(in: .whitespacesAndNewlines),
            interactive: terminal,
            isolation: isolation,
            sbxMode: sbxMode
        )
        if await model.launch(request) { prompt = "" }
    }
}

struct AgentPill: View {
    let name: String
    let connected: Bool

    var body: some View {
        HStack(spacing: 6) {
            Circle().fill(connected ? Color.green : Theme.subtle).frame(width: 6, height: 6)
            Text(name).font(.system(size: 13, weight: .medium)).lineLimit(1).fixedSize()
        }
        .padding(.horizontal, 12)
        .modifier(PillBackground())
    }
}

/// Capsule control with the design's hairline border and inset highlight.
struct PillBackground: ViewModifier {
    var hovering = false

    func body(content: Content) -> some View {
        content
            .frame(height: 30)
            .background(Capsule().fill(hovering ? Theme.hover : Theme.pill))
    }
}

/// Icon pill that widens on hover to reveal its label ("+ Add files" in the source).
struct ExpandingPill: View {
    let symbol: String
    let label: String
    let action: () -> Void
    @State private var hovering = false
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        Button(action: action) {
            HStack(spacing: 7) {
                Image(systemName: symbol).font(.system(size: 12, weight: .medium))
                if hovering {
                    Text(label).font(.system(size: 13, weight: .medium)).lineLimit(1).fixedSize()
                        .transition(.opacity)
                }
            }
            .padding(.horizontal, hovering ? 12 : 9)
            .frame(minWidth: 32)
            .modifier(PillBackground(hovering: hovering))
            .clipShape(Capsule())
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .onHover { over in
            withAnimation(reduceMotion ? nil : .timingCurve(0.22, 1, 0.36, 1, duration: 0.28)) { hovering = over }
        }
        .accessibilityLabel(label)
    }
}

/// Where the session runs, in the pill style. Never styled stronger than it is.
struct IsolationPill: View {
    let mode: String

    var body: some View {
        let description = IsolationLabel.describe(mode)
        let tint: Color = switch description.strength {
        case .none: .orange
        case .bounded: .teal
        case .container: .blue
        case .microVM: .green
        }
        HStack(spacing: 7) {
            Image(systemName: description.isStrong ? "lock.fill" : description.strength == .none ? "laptopcomputer" : "shippingbox")
                .font(.system(size: 10, weight: .semibold))
                .foregroundStyle(tint)
            Text(Theme.displayMode(mode)).font(.system(size: 13, weight: .medium)).lineLimit(1).fixedSize()
        }
        .padding(.horizontal, 12)
        .modifier(PillBackground())
    }
}

struct SendButton: View {
    var ready = false
    var busy = false
    var action: () -> Void = {}
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            ZStack {
                if busy {
                    ProgressView().controlSize(.small)
                } else {
                    Image(systemName: "arrow.up").font(.system(size: 13, weight: .semibold))
                }
            }
            .foregroundStyle(ready ? Theme.background : Theme.subtle)
            .frame(width: 32, height: 32)
            .background(Circle().fill(ready ? Theme.foreground.opacity(hovering ? 0.85 : 1) : Theme.pill))
            .scaleEffect(ready ? 1 : 0.94)
        }
        .buttonStyle(PressScale())
        .disabled(!ready)
        .onHover { hovering = $0 }
        .animation(Motion.spring, value: ready)
        .help("Start new session (⌘↩)")
        .accessibilityLabel("Start new session")
    }
}

struct PressScale: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed ? 0.92 : 1)
            .animation(Motion.fade, value: configuration.isPressed)
    }
}

// MARK: - Inspector (right)

struct Inspector: View {
    @Environment(AppModel.self) private var model
    let sessionId: String
    @State private var tab: Tab = .changes
    @State private var drawerPane: String? = nil

    enum Tab { case changes, merkle, details }

    var body: some View {
        let evidence = model.evidence[sessionId]
        let memory = model.sessionMemories[sessionId]
        let session = model.session(sessionId)
        let panes = model.panes[sessionId] ?? []
        let viewMode = session.map { model.effectiveViewMode(for: $0) } ?? .chat
        let hasEmbeddedTerminal = viewMode != .terminals && (model.isTerminal(sessionId) || !panes.isEmpty)
        let merkleStageCount = max(memory?.stageHistory.count ?? 0, panes.count)

        VStack(spacing: 0) {
            GitHeader(context: evidence?.gitContext, state: session?.state)
            HStack(spacing: 4) {
                InspectorTab(title: "Changes", count: evidence?.changes?.count, isOn: tab == .changes) { tab = .changes }
                InspectorTab(
                    title: "Merkle",
                    count: merkleStageCount,
                    isOn: tab == .merkle,
                    hasAlert: memory?.errorProvenance.hasError == true
                ) { tab = .merkle }
                InspectorTab(title: "Details", isOn: tab == .details) { tab = .details }
                Spacer()
                if let integrity = evidence?.integrity { IntegritySeal(integrity: integrity) }
            }
            .padding(.horizontal, 10).padding(.vertical, 8)
            Group {
                switch tab {
                case .changes: ChangesList(evidence: evidence)
                case .merkle: MerkleEvidenceView(evidence: evidence, memory: memory, panes: panes)
                case .details:
                    if let session { DetailsList(session: session, context: evidence?.gitContext) }
                }
            }
            .frame(maxHeight: .infinity)

            if let session, hasEmbeddedTerminal {
                EmbeddedTerminalDrawer(session: session, panes: panes, selectedPane: $drawerPane)
            }
        }
        .background(Theme.surface.opacity(0.45))
    }
}

/// Embedded tabbed terminal drawer in the right Inspector (Image 5).
struct EmbeddedTerminalDrawer: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession
    let panes: [AgentPane]
    @Binding var selectedPane: String?

    var body: some View {
        let displayPanes = panes.isEmpty
            ? [AgentPane(pane: "0", profileId: session.profileId, name: "Terminal",
                         status: session.isActive ? "working" : "done", exitCode: nil)]
            : panes
        let activePane = selectedPane.flatMap { id in displayPanes.first { $0.pane == id } } ?? displayPanes.first!

        VStack(spacing: 0) {
            HStack(spacing: 4) {
                ScrollView(.horizontal) {
                    HStack(spacing: 2) {
                        ForEach(displayPanes) { pane in
                            let on = pane.pane == activePane.pane
                            Button {
                                withAnimation(Motion.fade) { selectedPane = pane.pane }
                            } label: {
                                HStack(spacing: 5) {
                                    PaneStatusDot(status: pane.status)
                                    Text(displayPanes.count > 1 ? "\(pane.name)" : "Terminal")
                                        .font(Theme.caption.weight(on ? .semibold : .regular))
                                        .foregroundStyle(on ? Theme.foreground : Theme.muted)
                                }
                                .padding(.horizontal, 8)
                                .frame(height: 24)
                                .background(on ? Theme.selected : .clear, in: RoundedRectangle(cornerRadius: 6))
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
                .scrollIndicators(.never)

                Button {
                    withAnimation(Motion.snappy) { model.sessionViewMode[session.id] = .terminals }
                } label: {
                    JiggyIcon(symbol: "arrow.up.left.and.arrow.down.right", size: 10.5, effect: .wiggle, tint: Theme.muted)
                        .frame(width: 22, height: 22)
                }
                .buttonStyle(.plain)
                .help("Expand to Herdr multi-terminal grid")

                Button {
                    withAnimation(Motion.snappy) { model.showsTerminalDrawer.toggle() }
                } label: {
                    Image(systemName: model.showsTerminalDrawer ? "chevron.down" : "chevron.up")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(Theme.muted)
                        .frame(width: 22, height: 22)
                }
                .buttonStyle(.plain)
                .help(model.showsTerminalDrawer ? "Collapse terminal drawer" : "Expand terminal drawer")
            }
            .padding(.horizontal, 8)
            .frame(height: 32)
            .background(Theme.surface)

            if model.showsTerminalDrawer {
                TerminalPane(
                    sessionId: session.id,
                    pane: activePane.pane,
                    live: session.isActive && activePane.status != "done" && activePane.closed != true,
                    focused: false,
                    readOnly: true
                )
                .id("drawer-\(session.id)-\(activePane.pane)")
                .padding(.leading, 8)
                .padding(.top, 4)
                .background(Theme.background)
                .frame(height: 220)
            }
        }
    }
}

struct GitHeader: View {
    let context: GitContextSummary?
    let state: String?

    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: "arrow.triangle.branch").font(.system(size: 11)).foregroundStyle(Theme.muted)
            if let context, let branch = context.headBranch ?? context.headCommit.map({ String($0.prefix(8)) }) {
                Text(branch).font(Theme.monoSmall).lineLimit(1).truncationMode(.middle)
                if let base = context.baseRef {
                    Text("← \(base)").font(Theme.monoSmall).foregroundStyle(Theme.subtle).lineLimit(1)
                }
            } else {
                Text("No git context").font(Theme.small).foregroundStyle(Theme.subtle)
            }
            Spacer(minLength: 6)
            if let state {
                let style = StateStyle(state)
                Text(style.title).font(Theme.caption.weight(.medium)).foregroundStyle(style.color)
                    .padding(.horizontal, 7).padding(.vertical, 3)
                    .background(style.color.opacity(0.1), in: RoundedRectangle(cornerRadius: 5))
                    .fixedSize()
            }
        }
        .padding(.horizontal, 14)
        .frame(height: 44)
    }
}

struct InspectorTab: View {
    let title: String
    var count: Int?
    let isOn: Bool
    var hasAlert: Bool = false
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            HStack(spacing: 5) {
                if hasAlert {
                    Circle().fill(Color.red).frame(width: 5, height: 5)
                }
                Text(title)
                if let count { Text("\(count)").foregroundStyle(Theme.subtle).monospacedDigit() }
            }
            .font(Theme.small.weight(isOn ? .medium : .regular))
            .foregroundStyle(isOn ? Theme.foreground : Theme.muted)
            .padding(.horizontal, 9).padding(.vertical, 5)
            .background(isOn ? Theme.selected : .clear, in: RoundedRectangle(cornerRadius: 6))
        }
        .buttonStyle(.plain)
    }
}

struct MerkleEvidenceView: View {
    @Environment(AppModel.self) private var model
    let evidence: SessionEvidence?
    let memory: SessionMemoryDocument?
    var panes: [AgentPane] = []

    var body: some View {
        if memory == nil && evidence?.merkleRoot == nil {
            EmptyState(
                symbol: "point.3.connected.trianglepath.dotted",
                title: "No Merkle tree recorded",
                detail: "Single or legacy sessions without .odessus/session_memory.json do not have stage checkpoints."
            )
        } else {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if let root = memory?.merkleRoot ?? evidence?.merkleRoot {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Label("Current Merkle Root", systemImage: "point.3.connected.trianglepath.dotted")
                                    .font(Theme.small.weight(.semibold))
                                Spacer()
                                Button {
                                    NSPasteboard.general.clearContents()
                                    NSPasteboard.general.setString(root, forType: .string)
                                    model.notify(.info, "Copied Merkle Root", detail: String(root.prefix(16)))
                                } label: {
                                    Image(systemName: "doc.on.doc")
                                        .font(.system(size: 11))
                                        .foregroundStyle(Theme.muted)
                                }
                                .buttonStyle(.plain)
                                .help("Copy full Merkle root hash")
                            }
                            Text(root)
                                .font(Theme.monoSmall)
                                .foregroundStyle(Theme.muted)
                                .textSelection(.enabled)
                                .lineLimit(2)
                            if let diff = memory?.cumulativeDiff {
                                Text("+\(diff.added.count) added · ~\(diff.modified.count) modified · -\(diff.removed.count) removed")
                                    .font(Theme.caption)
                                    .foregroundStyle(Theme.subtle)
                            }
                        }
                        .padding(10)
                        .card(radius: 8)
                    }

                    if let err = memory?.errorProvenance, err.hasError {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 6) {
                                Image(systemName: "exclamationmark.triangle.fill")
                                    .foregroundStyle(.red)
                                Text("Error Provenance (Stage \((err.failedStage ?? 0) + 1) · exit \(err.exitCode))")
                                    .font(Theme.small.weight(.semibold))
                                    .foregroundStyle(.red)
                            }
                            if !err.culpritPaths.isEmpty {
                                Text("Culprit files: \(err.culpritPaths.joined(separator: ", "))")
                                    .font(Theme.monoSmall)
                                    .textSelection(.enabled)
                            }
                            if !err.culpritChunkHashes.isEmpty {
                                Text("Chunk hashes: \(err.culpritChunkHashes.map { String($0.prefix(10)) }.joined(separator: ", "))")
                                    .font(Theme.monoSmall)
                                    .foregroundStyle(Theme.muted)
                                    .textSelection(.enabled)
                            }
                            if !err.errorExcerpt.isEmpty {
                                Text(err.errorExcerpt)
                                    .font(Theme.monoSmall)
                                    .foregroundStyle(Theme.muted)
                                    .lineLimit(4)
                                    .textSelection(.enabled)
                            }
                        }
                        .padding(10)
                        .background(Color.red.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
                        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Color.red.opacity(0.25)))
                    }

                    if !panes.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("Connected Terminals (\(panes.count))")
                                .font(Theme.caption.weight(.semibold))
                                .foregroundStyle(Theme.subtle)
                            ForEach(panes) { pane in
                                VStack(alignment: .leading, spacing: 4) {
                                    HStack(spacing: 6) {
                                        PaneStatusDot(status: pane.status)
                                        Text("\(pane.name) #\(pane.pane)")
                                            .font(Theme.small.weight(.semibold))
                                        Spacer()
                                        Text(pane.status.replacingOccurrences(of: "_", with: " "))
                                            .font(Theme.monoSmall)
                                            .foregroundStyle(pane.needsPermission ? .orange : Theme.muted)
                                    }
                                    if let root = pane.merkleRoot {
                                        Text("Merkle Root: \(String(root.prefix(12)))")
                                            .font(Theme.monoSmall)
                                            .foregroundStyle(Theme.muted)
                                    }
                                    if let sid = pane.harnessSessionId {
                                        Text("Harness Session ID: \(sid)")
                                            .font(Theme.monoSmall)
                                            .foregroundStyle(Theme.subtle)
                                            .lineLimit(1)
                                            .truncationMode(.middle)
                                            .textSelection(.enabled)
                                    }
                                }
                                .padding(9)
                                .card(radius: 8)
                            }
                        }
                    }

                    if let memory, !memory.stageHistory.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            Text("Consecutive Stage Hash Chain")
                                .font(Theme.caption.weight(.semibold))
                                .foregroundStyle(Theme.subtle)
                            ForEach(memory.stageHistory) { stage in
                                VStack(alignment: .leading, spacing: 4) {
                                    HStack(spacing: 6) {
                                        PaneStatusDot(status: stage.status == "completed" ? "done" : stage.status)
                                        Text("Stage \(stage.index + 1) · \(stage.profileName)")
                                            .font(Theme.small.weight(.semibold))
                                        Spacer()
                                        Text("exit \(stage.exitCode)")
                                            .font(Theme.monoSmall)
                                            .foregroundStyle(stage.exitCode == 0 ? .green : .red)
                                    }
                                    Text("\(String(stage.rootBefore.prefix(8))) → \(String(stage.rootAfter.prefix(8)))")
                                        .font(Theme.monoSmall)
                                        .foregroundStyle(Theme.muted)
                                    if let sid = stage.harnessSessionId {
                                        Text("Harness Session ID: \(sid)")
                                            .font(Theme.monoSmall)
                                            .foregroundStyle(Theme.subtle)
                                            .lineLimit(1)
                                            .truncationMode(.middle)
                                            .textSelection(.enabled)
                                    }
                                    if !stage.modifiedPaths.isEmpty {
                                        Text(stage.modifiedPaths.joined(separator: ", "))
                                            .font(Theme.monoSmall)
                                            .foregroundStyle(Theme.muted)
                                            .lineLimit(2)
                                    }
                                }
                                .padding(9)
                                .card(radius: 8)
                            }
                        }
                    }
                }
                .padding(12)
            }
            .scrollIndicators(.never)
        }
    }
}

struct ChangesList: View {
    let evidence: SessionEvidence?

    var body: some View {
        if let evidence, !evidence.isReady {
            EmptyState(symbol: "doc.badge.ellipsis", title: "Changes unavailable", detail: evidence.reason)
        } else if let changes = evidence?.changes {
            if changes.count == 0 {
                EmptyState(symbol: "checkmark.circle", title: "No files changed")
            } else {
                ScrollView {
                    LazyVStack(spacing: 0) {
                        ForEach(rows(changes), id: \.path) { row in ChangeRow(path: row.path, kind: row.kind) }
                        if changes.truncated == true {
                            Text("List truncated by the control plane.")
                                .font(Theme.caption).foregroundStyle(Theme.subtle).padding(10)
                        }
                    }
                    .padding(.horizontal, 6)
                }
            }
        } else if evidence == nil {
            EmptyState(symbol: "circle.dotted", title: "Loading…")
        } else {
            EmptyState(symbol: "doc.text.magnifyingglass", title: "No change record",
                       detail: "This session did not record a changes.json fingerprint diff.")
        }
    }

    private func rows(_ changes: ChangeSet) -> [(path: String, kind: ChangeRow.Kind)] {
        (changes.modified.map { ($0, ChangeRow.Kind.modified) }
            + changes.added.map { ($0, .added) }
            + changes.removed.map { ($0, .removed) })
            .sorted { $0.0 < $1.0 }
            .map { (path: $0.0, kind: $0.1) }
    }
}

struct ChangeRow: View {
    enum Kind {
        case added, modified, removed
        var symbol: String { switch self { case .added: "plus.square" case .modified: "square.dashed" case .removed: "minus.square" } }
        var color: Color { switch self { case .added: .green case .modified: .yellow case .removed: .red } }
        var label: String { switch self { case .added: "Added" case .modified: "Modified" case .removed: "Removed" } }
    }

    let path: String
    let kind: Kind
    @State private var hovering = false

    var body: some View {
        let url = URL(fileURLWithPath: path)
        let directory = (path as NSString).deletingLastPathComponent
        HStack(spacing: 6) {
            if !directory.isEmpty {
                Text(directory + "/").foregroundStyle(Theme.subtle).lineLimit(1).truncationMode(.head)
            }
            Text(url.lastPathComponent).lineLimit(1).layoutPriority(1)
            Spacer(minLength: 4)
            Image(systemName: kind.symbol).font(.system(size: 11)).foregroundStyle(kind.color)
        }
        .font(Theme.small)
        .padding(.horizontal, 8)
        .frame(height: 28)
        .background(RoundedRectangle(cornerRadius: 6).fill(hovering ? Theme.hover : .clear))
        .onHover { hovering = $0 }
        .help("\(kind.label): \(path)")
    }
}

struct DetailsList: View {
    let session: ManagedSession
    let context: GitContextSummary?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                row("Isolation") { IsolationBadge(mode: session.isolationMode) }
                row("Repository") { value(session.repository) }
                row("Workspace") { value(session.workspace) }
                row("Evidence") { value(session.evidenceDirectory) }
                if let pid = session.processId { row("Process") { value("\(pid)") } }
                if let commit = context?.headCommit { row("Head") { value(String(commit.prefix(12))) } }
                if let base = context?.mergeBase { row("Merge base") { value(String(base.prefix(12))) } }
                if let dirty = context?.dirty { row("Worktree") { value(dirty ? "dirty at start" : "clean at start") } }
                row("Session") { value(session.id) }
            }
            .padding(.horizontal, 14)
        }
    }

    private func row<Content: View>(_ label: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label).font(Theme.caption).foregroundStyle(Theme.subtle)
            content()
        }
        .padding(.vertical, 8)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func value(_ text: String) -> some View {
        Text(text).font(Theme.monoSmall).foregroundStyle(Theme.muted)
            .textSelection(.enabled).lineLimit(2).truncationMode(.middle)
    }
}

/// Explains a tripwire failure instead of leaving a bare "Failed".
struct OriginalChangedNotice: View {
    let paths: [String]
    @State private var expanded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange).font(.system(size: 11))
                Text("The original repository changed while this session ran, so it was marked failed.")
                    .font(Theme.small)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Text("The agent works in a copy; changes to the original mean something outside that copy wrote to it, either the agent escaping or you editing the repo during the run.")
                .font(Theme.caption).foregroundStyle(Theme.muted)
                .fixedSize(horizontal: false, vertical: true)
            VStack(alignment: .leading, spacing: 3) {
                ForEach(expanded ? paths : Array(paths.prefix(4)), id: \.self) { path in
                    Text(path).font(Theme.monoSmall).foregroundStyle(Theme.foreground).textSelection(.enabled)
                }
            }
            if paths.count > 4 {
                Button(expanded ? "Show less" : "Show all \(paths.count)") {
                    withAnimation(Motion.snappy) { expanded.toggle() }
                }
                .buttonStyle(.plain).font(Theme.caption).foregroundStyle(Theme.muted)
            }
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.orange.opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Color.orange.opacity(0.2)))
    }
}

struct StartCard: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        HStack(spacing: 14) {
            VStack(alignment: .leading, spacing: 4) {
                Text("Start a session").font(.system(size: 15, weight: .semibold))
                Text(subtitle).font(Theme.small).foregroundStyle(Theme.muted)
            }
            Spacer()
            Button {
                model.startNewSession()
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: "plus")
                    Text("New session")
                    Text("⌘N").foregroundStyle(Theme.background.opacity(0.55))
                }
            }
            .buttonStyle(.primaryAction)
        }
        .padding(18)
        .card(radius: 16)
    }

    private var subtitle: String {
        let count = model.connectedProfiles.count
        if model.profiles == nil { return "Discovering agents…" }
        if count == 0 { return "No connected agents yet. Connect one in Settings." }
        return "\(count) connected agent\(count == 1 ? "" : "s") ready"
    }
}

/// Whether this session's evidence still matches its hash chain.
struct IntegritySeal: View {
    let integrity: EvidenceIntegrity

    var body: some View {
        let (symbol, title, tint): (String, String, Color) =
            integrity.valid ? ("checkmark.seal.fill", "Intact", .green)
            : integrity.isLegacy ? ("seal", "Unchained", Theme.subtle)
            : ("exclamationmark.octagon.fill", "Tampered", .red)
        HStack(spacing: 4) {
            Image(systemName: symbol).font(.system(size: 10))
            Text(title).font(Theme.caption.weight(.medium))
        }
        .foregroundStyle(tint)
        .padding(.horizontal, 7).padding(.vertical, 3)
        .background(tint.opacity(0.1), in: Capsule())
        .help(help)
    }

    private var help: String {
        if integrity.valid {
            return "Evidence hash chain verified: \(integrity.events) events. Head \(integrity.head?.prefix(16) ?? "")…"
        }
        if integrity.isLegacy { return "Recorded before evidence was hash-chained; it can't be verified." }
        return "Evidence does not match its hash chain:\n" + integrity.problems.joined(separator: "\n")
    }
}
