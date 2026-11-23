import AppKit
import OdessusKit
import SwiftTerm
import SwiftUI

/// An agent's own terminal UI, rendered by SwiftTerm. The control plane owns
/// the PTY: bytes are paged from it and keystrokes/resizes are sent to it, so
/// policy and evidence still apply. Finished sessions replay their transcript.
struct TerminalPane: NSViewRepresentable {
    @Environment(AppModel.self) private var model
    @Environment(\.colorScheme) private var colorScheme
    let sessionId: String
    var pane: String = "0"
    let live: Bool
    var focused: Bool = true
    var readOnly: Bool = false

    func makeCoordinator() -> TerminalBridge {
        TerminalBridge(sessionId: sessionId, pane: pane, readOnly: readOnly, model: model)
    }

    func makeNSView(context: Context) -> TerminalView {
        let view = TerminalView(frame: .zero)
        view.terminalDelegate = context.coordinator
        view.font = NSFont.monospacedSystemFont(ofSize: 12.5, weight: .regular)
        applyColors(to: view)
        view.optionAsMetaKey = true
        context.coordinator.attach(view, live: live)
        if focused && !readOnly { DispatchQueue.main.async { view.window?.makeFirstResponder(view) } }
        return view
    }

    func updateNSView(_ view: TerminalView, context: Context) {
        applyColors(to: view)
        context.coordinator.readOnly = readOnly
        context.coordinator.setLive(live)
        // Keyboard focus follows the focused pane (click, ⌘⌥←/→).
        if focused && !readOnly, view.window?.firstResponder !== view {
            DispatchQueue.main.async { view.window?.makeFirstResponder(view) }
        }
    }

    private func applyColors(to view: TerminalView) {
        let bg = Theme.resolvedBackgroundNSColor(for: colorScheme)
        let fg = Theme.resolvedForegroundNSColor(for: colorScheme)
        let caret = Theme.resolvedCaretNSColor(for: colorScheme)
        if view.nativeBackgroundColor != bg || view.nativeForegroundColor != fg {
            view.nativeBackgroundColor = bg
            view.nativeForegroundColor = fg
            view.caretColor = caret
            view.needsDisplay = true
        }
    }

    static func dismantleNSView(_ view: TerminalView, coordinator: TerminalBridge) {
        coordinator.stop()
    }
}

/// Pumps bytes between the control plane and the terminal view.
@MainActor
final class TerminalBridge: NSObject, TerminalViewDelegate {
    let sessionId: String
    let pane: String
    var readOnly: Bool
    private weak var model: AppModel?
    private weak var view: TerminalView?
    private var cursor = 0
    private var outputFilter = TerminalOutputFilter()
    private var poller: Task<Void, Never>?
    private var pendingInput = Data()
    private var sending = false
    private var lastSize: (Int, Int)?
    private(set) var ended = false

    init(sessionId: String, pane: String, readOnly: Bool = false, model: AppModel) {
        self.sessionId = sessionId
        self.pane = pane
        self.readOnly = readOnly
        self.model = model
    }

    func attach(_ view: TerminalView, live: Bool) {
        self.view = view
        poller = Task { [weak self] in await self?.pump() }
    }

    func setLive(_ live: Bool) {
        if live, ended == false, poller == nil { poller = Task { [weak self] in await self?.pump() } }
    }

    func stop() {
        poller?.cancel()
        poller = nil
    }

    /// Reads as fast as data arrives, then eases off while the screen is idle.
    private func pump() async {
        var idle = Duration.milliseconds(40)
        while !Task.isCancelled {
            guard let client = model?.client else {
                try? await Task.sleep(for: .milliseconds(250))
                continue
            }
            do {
                let page = try await client.terminalRead(sessionId: sessionId, cursor: cursor, pane: pane)
                guard page.isReady else {
                    view?.feed(text: "\r\n\u{1b}[33m[\(page.reason ?? "terminal unavailable")]\u{1b}[0m\r\n")
                    return
                }
                let bytes = page.bytes
                if !bytes.isEmpty {
                    view?.feed(byteArray: ArraySlice(outputFilter.filter([UInt8](bytes))))
                    idle = .milliseconds(16)
                } else {
                    idle = min(idle * 2, .milliseconds(200))
                }
                cursor = page.cursor ?? cursor
                if page.ended == true, bytes.isEmpty {
                    ended = true
                    view?.feed(text: "\r\n\u{1b}[2m[session ended]\u{1b}[0m\r\n")
                    await model?.refresh()
                    return
                }
            } catch {
                idle = .milliseconds(500)
            }
            try? await Task.sleep(for: idle)
        }
    }

    private func flushInput() {
        guard !sending, !pendingInput.isEmpty, let client = model?.client, !ended else { return }
        let chunk = pendingInput
        pendingInput.removeAll()
        sending = true
        let id = sessionId, pane = pane
        Task { [weak self] in
            let result = try? await client.terminalWrite(sessionId: id, data: chunk, pane: pane)
            guard let self else { return }
            self.sending = false
            if let result, result.status != "ready" {
                self.view?.feed(text: "\r\n\u{1b}[33m[\(result.reason ?? "input refused")]\u{1b}[0m\r\n")
                self.pendingInput.removeAll()
                return
            }
            self.flushInput()
        }
    }

    // MARK: TerminalViewDelegate

    nonisolated func send(source: TerminalView, data: ArraySlice<UInt8>) {
        let bytes = Data(data)
        MainActor.assumeIsolated {
            guard !readOnly else { return }
            pendingInput.append(bytes)
            flushInput()
        }
    }

    nonisolated func sizeChanged(source: TerminalView, newCols: Int, newRows: Int) {
        MainActor.assumeIsolated {
            guard !readOnly, newCols >= 20, newRows >= 5, lastSize.map({ $0 != (newCols, newRows) }) ?? true,
                  let client = model?.client, !ended else { return }
            lastSize = (newCols, newRows)
            let id = sessionId, pane = pane
            Task { _ = try? await client.terminalResize(sessionId: id, cols: min(newCols, 500), rows: min(newRows, 300), pane: pane) }
        }
    }

    nonisolated func setTerminalTitle(source: TerminalView, title: String) {}
    nonisolated func hostCurrentDirectoryUpdate(source: TerminalView, directory: String?) {}
    nonisolated func scrolled(source: TerminalView, position: Double) {}
    nonisolated func bell(source: TerminalView) { NSSound.beep() }
    nonisolated func rangeChanged(source: TerminalView, startY: Int, endY: Int) {}
    nonisolated func iTermContent(source: TerminalView, content: ArraySlice<UInt8>) {}

    nonisolated func requestOpenLink(source: TerminalView, link: String, params: [String: String]) {
        // Only web links; never file:// or custom schemes from agent output.
        guard let url = URL(string: link), ["http", "https"].contains(url.scheme?.lowercased() ?? "") else { return }
        DispatchQueue.main.async { NSWorkspace.shared.open(url) }
    }

    nonisolated func clipboardCopy(source: TerminalView, content: Data) {
        guard let text = String(data: content, encoding: .utf8) else { return }
        DispatchQueue.main.async {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        }
    }
}

/// A terminal session: one or more agents sharing the working copy, tiled
/// dynamically like herdr panes with close & replay history preservation.
struct TerminalSessionView: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession

    private var allPanes: [AgentPane] {
        if let live = model.panes[session.id], !live.isEmpty {
            return live
        }
        if let memory = model.sessionMemories[session.id], !memory.stageHistory.isEmpty {
            return memory.stageHistory.map { stage in
                AgentPane(
                    pane: stage.paneId ?? String(stage.index),
                    profileId: nil,
                    name: stage.profileName,
                    status: stage.status == "completed" ? "done" : stage.status,
                    exitCode: stage.exitCode,
                    harnessSessionId: stage.harnessSessionId,
                    stageIndex: stage.index,
                    closed: true,
                    merkleRoot: stage.rootAfter
                )
            }
        }
        return [
            AgentPane(
                pane: "0",
                profileId: session.profileId,
                name: model.profile(session.profileId)?.name ?? "agent",
                status: session.isActive ? "working" : "done",
                exitCode: nil
            )
        ]
    }

    private var visiblePanes: [AgentPane] {
        let closedSet = model.closedTerminalPanes[session.id] ?? []
        if let replay = model.replayingPane[session.id],
           let found = allPanes.first(where: { $0.pane == replay }) {
            return [found]
        }
        return allPanes.filter { pane in
            if closedSet.contains(pane.pane) { return false }
            if session.isActive {
                return pane.closed != true && pane.status != "queued"
            }
            return true
        }
    }

    var body: some View {
        if !model.isTerminal(session.id) && (model.panes[session.id]?.isEmpty ?? true) {
            VStack(spacing: 16) {
                Spacer()
                Image(systemName: "text.bubble")
                    .font(.system(size: 24, weight: .light))
                    .foregroundStyle(Theme.subtle)
                VStack(spacing: 6) {
                    Text("Chat Session")
                        .font(Theme.body.weight(.semibold))
                    Text("This conversation ran in streaming Chat mode.")
                        .font(Theme.small)
                        .foregroundStyle(Theme.muted)
                }
                HStack(spacing: 10) {
                    Button("Switch to Chat") {
                        withAnimation(Motion.snappy) { model.sessionViewMode[session.id] = .chat }
                    }
                    .buttonStyle(.primaryAction)
                    Button("New Terminal in \(Project(repository: session.repository, sessions: []).name)") {
                        model.draft.terminal = true
                        model.startNewSession(repository: session.repository, profileId: session.profileId)
                    }
                    .buttonStyle(.secondaryAction)
                }
                Spacer()
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .padding(24)
            .background(Theme.background)
        } else {
            let panes = allPanes
            let visible = visiblePanes
            let focused = model.focusedPane[session.id] ?? visible.first?.pane ?? "0"
            VStack(spacing: 0) {
                AgentStrip(session: session, panes: panes, visiblePanes: visible, focused: focused)
                if visible.isEmpty {
                    SessionClosedHistoryView(
                        session: session,
                        panes: panes,
                        memory: model.sessionMemories[session.id]
                    )
                } else {
                    PaneGrid(count: visible.count) { index in
                        let pane = visible[index]
                        PaneView(
                            session: session,
                            pane: pane,
                            focused: pane.pane == focused,
                            solo: visible.count == 1
                        )
                    }
                    .padding(visible.count == 1 ? 4 : 8)
                    .background(Theme.sidebar)
                    .animation(Motion.snappy, value: visible.map(\.pane))
                }
            }
        }
    }
}

/// Dynamic responsive Herdr grid: 1 full, 2 split, 3 -> [2, 1] full-width bottom, 4 -> 2×2, 5–6 -> 3×2.
struct PaneGrid<Cell: View>: View {
    let count: Int
    @ViewBuilder let cell: (Int) -> Cell

    var body: some View {
        GeometryReader { geo in
            let aspect = Double(geo.size.width / max(geo.size.height, 1))
            let dim = PaneGridDimensions.calculate(count: count, aspectRatio: aspect)
            let rows = PaneGridDimensions.rowCounts(total: count, dim: dim)
            VStack(spacing: 8) {
                ForEach(Array(rows.enumerated()), id: \.offset) { rowIndex, rowCount in
                    let start = rows.prefix(rowIndex).reduce(0, +)
                    HStack(spacing: 8) {
                        ForEach(0..<rowCount, id: \.self) { col in
                            let index = start + col
                            if index < count {
                                cell(index)
                                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                                    .transition(.opacity.combined(with: .scale(scale: 0.98)))
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .animation(Motion.snappy, value: count)
        }
    }
}

struct PaneView: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession
    let pane: AgentPane
    let focused: Bool
    let solo: Bool
    @State private var hovering = false
    @State private var copiedId = false

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                PaneStatusDot(status: pane.status)
                Text(pane.name)
                    .font(Theme.small.weight(.semibold))
                if let stageIdx = pane.stageIndex {
                    Text("Stage \(stageIdx + 1)")
                        .font(Theme.caption.weight(.medium))
                        .foregroundStyle(Theme.muted)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Theme.pill, in: Capsule())
                }
                if let fullSid = pane.harnessSessionId, let shortSid = pane.shortHarnessSessionId {
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(fullSid, forType: .string)
                        copiedId = true
                        Task {
                            try? await Task.sleep(for: .seconds(1.5))
                            copiedId = false
                        }
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: copiedId ? "checkmark" : "number")
                                .font(.system(size: 8.5, weight: .semibold))
                            Text(copiedId ? "Copied" : shortSid)
                                .font(Theme.monoSmall)
                        }
                        .foregroundStyle(copiedId ? .green : Theme.subtle)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Theme.pill.opacity(0.7), in: Capsule())
                    }
                    .buttonStyle(.plain)
                    .help("Copy harness session ID: \(fullSid)")
                }
                Text(statusTitle)
                    .font(Theme.caption)
                    .foregroundStyle(Theme.muted)
                Spacer()
                if model.replayingPane[session.id] == pane.pane {
                    Text("Replay")
                        .font(Theme.caption.weight(.medium))
                        .foregroundStyle(Theme.accent)
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Theme.accent.opacity(0.12), in: Capsule())
                }
                Button {
                    Task { await model.closeTerminalPane(sessionId: session.id, pane: pane.pane) }
                } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 9.5, weight: .bold))
                        .foregroundStyle(hovering || focused ? Theme.foreground : Theme.subtle)
                        .frame(width: 20, height: 20)
                        .background(hovering ? Theme.hover : .clear, in: RoundedRectangle(cornerRadius: 5))
                }
                .buttonStyle(.plain)
                .help("Close terminal (preserves harness session ID & history)")
            }
            .padding(.horizontal, 10)
            .frame(height: 30)
            .background(focused ? Theme.selected.opacity(0.85) : Theme.surface.opacity(0.55))
            .contentShape(Rectangle())
            .onTapGesture { withAnimation(Motion.fade) { model.focusedPane[session.id] = pane.pane } }

            TerminalPane(
                sessionId: session.id,
                pane: pane.pane,
                live: session.isActive && pane.status != "done" && pane.closed != true,
                focused: focused
            )
            .id("\(session.id)-\(pane.pane)")
            .padding(.leading, 10)
            .padding(.top, 6)
            .background(Theme.background)
            .simultaneousGesture(TapGesture().onEnded { model.focusedPane[session.id] = pane.pane })
        }
        .clipShape(RoundedRectangle(cornerRadius: 10))
        .overlay {
            RoundedRectangle(cornerRadius: 10)
                .strokeBorder(focused && !solo ? Theme.accent.opacity(0.45) : Theme.hairline, lineWidth: focused && !solo ? 1.5 : 0.5)
        }
        .shadow(color: .black.opacity(0.06), radius: 6, y: 2)
        .onHover { over in withAnimation(Motion.fade) { hovering = over } }
    }

    private var statusTitle: String {
        switch pane.status {
        case "working": "working"
        case "idle": "waiting for you"
        case "done": pane.exitCode.map { $0 == 0 ? "done" : "exited \($0)" } ?? "done"
        default: pane.status
        }
    }
}

/// herdr vocabulary: working pulses, idle waits for you, done is quiet.
struct PaneStatusDot: View {
    let status: String
    var body: some View {
        switch status {
        case "working": StatusDot(color: .blue, pulsing: true)
        case "idle": StatusDot(color: .orange)
        case "queued": StatusDot(color: .gray.opacity(0.6))
        default: StatusDot(color: Theme.subtle)
        }
    }
}

/// Session stage history & active harness bar; closed stages remain clickable to replay.
struct AgentStrip: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession
    let panes: [AgentPane]
    let visiblePanes: [AgentPane]
    let focused: String

    var body: some View {
        let visibleIds = Set(visiblePanes.map(\.pane))
        let merkleRoot = model.sessionMemories[session.id]?.merkleRoot
            ?? panes.compactMap(\.merkleRoot).last
            ?? model.evidence[session.id]?.merkleRoot

        HStack(spacing: 6) {
            ScrollView(.horizontal) {
                HStack(spacing: 6) {
                    ForEach(panes) { pane in
                        let isVisible = visibleIds.contains(pane.pane)
                        let isSelected = pane.pane == focused && isVisible
                        let isReplaying = model.replayingPane[session.id] == pane.pane
                        Button {
                            if isVisible && !isReplaying {
                                withAnimation(Motion.fade) { model.focusedPane[session.id] = pane.pane }
                            } else {
                                model.openReplayPane(sessionId: session.id, pane: pane.pane)
                            }
                        } label: {
                            HStack(spacing: 6) {
                                PaneStatusDot(status: pane.status)
                                Text(pane.name)
                                    .font(Theme.small.weight(isSelected || isReplaying ? .semibold : .regular))
                                if let shortSid = pane.shortHarnessSessionId {
                                    Text("#\(shortSid)")
                                        .font(Theme.monoSmall)
                                        .foregroundStyle(Theme.subtle)
                                }
                                if !isVisible && pane.status != "queued" {
                                    Image(systemName: "clock.arrow.circlepath")
                                        .font(.system(size: 10))
                                        .foregroundStyle(Theme.muted)
                                }
                            }
                            .padding(.horizontal, 10)
                            .frame(height: 26)
                            .background(
                                Capsule().fill(
                                    isSelected || isReplaying
                                        ? Theme.selected
                                        : isVisible ? Theme.surface.opacity(0.85) : .clear
                                )
                            )
                            .overlay(
                                Capsule().strokeBorder(isReplaying ? Theme.accent.opacity(0.5) : .clear)
                            )
                        }
                        .buttonStyle(.plain)
                        .help(chipHelp(pane: pane, isVisible: isVisible))
                    }
                }
            }
            .scrollIndicators(.never)

            if session.isActive {
                Menu {
                    Section("Add an agent to this session") {
                        ForEach(model.connectedProfiles) { profile in
                            Button(model.label(for: profile)) {
                                Task { await model.addAgent(sessionId: session.id, profileId: profile.id) }
                            }
                        }
                    }
                } label: {
                    Label("Agent", systemImage: "plus")
                        .font(Theme.small.weight(.medium))
                        .padding(.horizontal, 10)
                        .frame(height: 26)
                        .background(Capsule().fill(Theme.pill))
                }
                .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).fixedSize()
                .help("Add another agent working in the same copy (⌘T)")
                .disabled(panes.count >= 6 || model.inFlight.contains("add-agent"))
            }

            Spacer(minLength: 6)

            if let root = merkleRoot, !root.isEmpty {
                Button {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(root, forType: .string)
                    model.notify(.info, "Copied Merkle Root", detail: String(root.prefix(16)))
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "point.3.connected.trianglepath.dotted")
                            .font(.system(size: 10, weight: .semibold))
                        Text(String(root.prefix(8)))
                            .font(Theme.monoSmall)
                    }
                    .foregroundStyle(Theme.muted)
                    .padding(.horizontal, 8)
                    .frame(height: 24)
                    .background(Theme.pill, in: Capsule())
                }
                .buttonStyle(.plain)
                .help("Unified Merkle root: \(root)")
            }

            IsolationBadge(mode: session.isolationMode)
        }
        .padding(.horizontal, 12)
        .frame(height: 42)
    }

    private func chipHelp(pane: AgentPane, isVisible: Bool) -> String {
        let sid = pane.harnessSessionId ?? "none"
        if !isVisible && pane.status != "queued" {
            return "Closed terminal · Harness Session ID: \(sid) · Click to replay transcript"
        }
        return "\(pane.name) (\(pane.status)) · Harness Session ID: \(sid)"
    }
}

/// Preserved conversation & stage history shown when all interactive terminals are closed.
struct SessionClosedHistoryView: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession
    let panes: [AgentPane]
    let memory: SessionMemoryDocument?

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    VStack(alignment: .leading, spacing: 6) {
                        HStack {
                            Image(systemName: "clock.arrow.2.circlepath")
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(Theme.muted)
                            Text("Session Conversation & Harness History")
                                .font(.system(size: 15, weight: .semibold))
                            Spacer()
                            if let root = memory?.merkleRoot, !root.isEmpty {
                                Text("Merkle \(String(root.prefix(10)))")
                                    .font(Theme.monoSmall)
                                    .foregroundStyle(Theme.muted)
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3)
                                    .background(Theme.pill, in: Capsule())
                            }
                        }
                        if let objective = memory?.objective ?? model.launchedPrompts[session.id], !objective.isEmpty {
                            Text(objective)
                                .font(Theme.body)
                                .foregroundStyle(Theme.muted)
                                .textSelection(.enabled)
                        } else {
                            Text("All terminals closed cleanly. Select any stage below to replay its transcript and harness session ID.")
                                .font(Theme.small)
                                .foregroundStyle(Theme.subtle)
                        }
                    }
                    .padding(14)
                    .card(radius: 12)

                    if let provenance = memory?.errorProvenance, provenance.hasError {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack(spacing: 6) {
                                Image(systemName: "exclamationmark.octagon.fill")
                                    .foregroundStyle(.red)
                                Text("Error Provenance · Stage \((provenance.failedStage ?? 0) + 1) (exit \(provenance.exitCode))")
                                    .font(Theme.small.weight(.semibold))
                                    .foregroundStyle(.red)
                            }
                            if !provenance.culpritPaths.isEmpty {
                                Text("Culprit files: \(provenance.culpritPaths.joined(separator: ", "))")
                                    .font(Theme.monoSmall)
                                    .textSelection(.enabled)
                            }
                            if !provenance.errorExcerpt.isEmpty {
                                Text(provenance.errorExcerpt)
                                    .font(Theme.monoSmall)
                                    .foregroundStyle(Theme.muted)
                                    .lineLimit(5)
                                    .textSelection(.enabled)
                            }
                        }
                        .padding(12)
                        .background(Color.red.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
                        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Color.red.opacity(0.22)))
                    }

                    if let memory, !memory.stageHistory.isEmpty {
                        ForEach(memory.stageHistory) { stage in
                            stageCard(
                                paneId: stage.paneId ?? String(stage.index),
                                title: stage.profileName,
                                stageNumber: stage.index + 1,
                                harnessSessionId: stage.harnessSessionId,
                                status: stage.status,
                                exitCode: stage.exitCode,
                                modifiedCount: stage.modifiedPaths.count,
                                rootAfter: stage.rootAfter
                            )
                        }
                    } else {
                        ForEach(panes) { pane in
                            stageCard(
                                paneId: pane.pane,
                                title: pane.name,
                                stageNumber: (pane.stageIndex ?? Int(pane.pane) ?? 0) + 1,
                                harnessSessionId: pane.harnessSessionId,
                                status: pane.status,
                                exitCode: pane.exitCode,
                                modifiedCount: nil,
                                rootAfter: pane.merkleRoot
                            )
                        }
                    }
                }
                .padding(20)
                .frame(maxWidth: 820)
                .frame(maxWidth: .infinity)
            }
            Composer(session: session)
        }
        .background(Theme.background)
    }

    private func stageCard(
        paneId: String,
        title: String,
        stageNumber: Int,
        harnessSessionId: String?,
        status: String,
        exitCode: Int?,
        modifiedCount: Int?,
        rootAfter: String?
    ) -> some View {
        HStack(spacing: 12) {
            PaneStatusDot(status: status == "completed" ? "done" : status)
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 8) {
                    Text("Stage \(stageNumber) · \(title)")
                        .font(Theme.body.weight(.semibold))
                    if let exitCode {
                        Text(exitCode == 0 ? "exit 0" : "exit \(exitCode)")
                            .font(Theme.monoSmall)
                            .foregroundStyle(exitCode == 0 ? .green : .red)
                    }
                    if let modifiedCount, modifiedCount > 0 {
                        Text("\(modifiedCount) files")
                            .font(Theme.caption)
                            .foregroundStyle(Theme.muted)
                    }
                }
                HStack(spacing: 10) {
                    if let sid = harnessSessionId {
                        Button {
                            NSPasteboard.general.clearContents()
                            NSPasteboard.general.setString(sid, forType: .string)
                            model.notify(.info, "Copied Harness Session ID", detail: sid)
                        } label: {
                            Label("ID: \(sid)", systemImage: "doc.on.doc")
                                .font(Theme.monoSmall)
                                .foregroundStyle(Theme.muted)
                        }
                        .buttonStyle(.plain)
                    }
                    if let rootAfter, !rootAfter.isEmpty {
                        Text("Root: \(String(rootAfter.prefix(10)))")
                            .font(Theme.monoSmall)
                            .foregroundStyle(Theme.subtle)
                    }
                }
            }
            Spacer()
            Button {
                model.openReplayPane(sessionId: session.id, pane: paneId)
            } label: {
                Label("Replay", systemImage: "play.circle")
                    .font(Theme.small.weight(.medium))
            }
            .buttonStyle(.secondaryAction)
        }
        .padding(12)
        .card(radius: 10)
    }
}
