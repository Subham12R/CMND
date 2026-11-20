import AppKit
import OdessusKit
import SwiftTerm
import SwiftUI

/// An agent's own terminal UI, rendered by SwiftTerm. The control plane owns
/// the PTY: bytes are paged from it and keystrokes/resizes are sent to it, so
/// policy and evidence still apply. Finished sessions replay their transcript.
struct TerminalPane: NSViewRepresentable {
    @Environment(AppModel.self) private var model
    let sessionId: String
    var pane: String = "0"
    let live: Bool
    var focused: Bool = true

    func makeCoordinator() -> TerminalBridge {
        TerminalBridge(sessionId: sessionId, pane: pane, model: model)
    }

    func makeNSView(context: Context) -> TerminalView {
        let view = TerminalView(frame: .zero)
        view.terminalDelegate = context.coordinator
        view.font = NSFont.monospacedSystemFont(ofSize: 12.5, weight: .regular)
        view.nativeBackgroundColor = NSColor(Theme.background)
        view.nativeForegroundColor = NSColor(Theme.foreground)
        view.caretColor = NSColor(Theme.muted)
        view.optionAsMetaKey = true
        context.coordinator.attach(view, live: live)
        if focused { DispatchQueue.main.async { view.window?.makeFirstResponder(view) } }
        return view
    }

    func updateNSView(_ view: TerminalView, context: Context) {
        context.coordinator.setLive(live)
        // Keyboard focus follows the focused pane (click, ⌘⌥←/→).
        if focused, view.window?.firstResponder !== view {
            DispatchQueue.main.async { view.window?.makeFirstResponder(view) }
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
    private weak var model: AppModel?
    private weak var view: TerminalView?
    private var cursor = 0
    private var outputFilter = TerminalOutputFilter()
    private var poller: Task<Void, Never>?
    private var pendingInput = Data()
    private var sending = false
    private var lastSize: (Int, Int)?
    private(set) var ended = false

    init(sessionId: String, pane: String, model: AppModel) {
        self.sessionId = sessionId
        self.pane = pane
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
            pendingInput.append(bytes)
            flushInput()
        }
    }

    nonisolated func sizeChanged(source: TerminalView, newCols: Int, newRows: Int) {
        MainActor.assumeIsolated {
            guard newCols >= 20, newRows >= 5, lastSize.map({ $0 != (newCols, newRows) }) ?? true,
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
/// like herdr panes, each with a live status.
struct TerminalSessionView: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession

    var body: some View {
        let panes = model.panes[session.id] ?? [AgentPane(pane: "0", profileId: session.profileId,
                                                          name: model.profile(session.profileId)?.name ?? "agent",
                                                          status: session.isActive ? "working" : "done", exitCode: nil)]
        let focused = model.focusedPane[session.id] ?? "0"
        VStack(spacing: 0) {
            AgentStrip(session: session, panes: panes, focused: focused)
            HLine()
            PaneGrid(count: panes.count) { index in
                let pane = panes[index]
                PaneView(session: session, pane: pane, focused: pane.pane == focused, solo: panes.count == 1)
            }
            .padding(panes.count == 1 ? 0 : 6)
            .background(panes.count == 1 ? Theme.background : Theme.sidebar)
            .animation(Motion.snappy, value: panes.map(\.pane))
        }
    }
}

/// Tiles 1 → full, 2 → side by side, 3–4 → 2×2, 5–6 → 3×2.
struct PaneGrid<Cell: View>: View {
    let count: Int
    @ViewBuilder let cell: (Int) -> Cell

    var body: some View {
        let columns = count <= 1 ? 1 : count <= 4 ? 2 : 3
        let rows = Int((Double(count) / Double(columns)).rounded(.up))
        VStack(spacing: 6) {
            ForEach(0..<rows, id: \.self) { row in
                HStack(spacing: 6) {
                    ForEach(0..<columns, id: \.self) { column in
                        let index = row * columns + column
                        if index < count {
                            cell(index)
                                .transition(.opacity.combined(with: .scale(scale: 0.98)))
                        }
                    }
                }
            }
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

    var body: some View {
        VStack(spacing: 0) {
            if !solo {
                HStack(spacing: 8) {
                    PaneStatusDot(status: pane.status)
                    Text(pane.name).font(Theme.small.weight(.semibold))
                    Text(statusTitle).font(Theme.caption).foregroundStyle(Theme.muted)
                    Spacer()
                    if !pane.isMain, pane.status != "done" {
                        Button { Task { await model.closeAgent(sessionId: session.id, pane: pane.pane) } } label: {
                            Image(systemName: "xmark").font(.system(size: 9, weight: .bold)).foregroundStyle(Theme.subtle)
                        }
                        .buttonStyle(.plain)
                        .opacity(hovering || focused ? 1 : 0)
                        .help("Stop this agent")
                    }
                }
                .padding(.horizontal, 10).frame(height: 28)
                .background(focused ? Theme.selected : Theme.surface.opacity(0.4))
                .contentShape(Rectangle())
                .onTapGesture { withAnimation(Motion.fade) { model.focusedPane[session.id] = pane.pane } }
            }
            TerminalPane(sessionId: session.id, pane: pane.pane,
                         live: session.isActive && pane.status != "done", focused: focused)
                .id("\(session.id)-\(pane.pane)")
                .padding(.leading, 10).padding(.top, 6)
                .background(Theme.background)
                .simultaneousGesture(TapGesture().onEnded { model.focusedPane[session.id] = pane.pane })
        }
        .clipShape(RoundedRectangle(cornerRadius: solo ? 0 : 8))
        .overlay {
            if !solo {
                RoundedRectangle(cornerRadius: 8)
                    .strokeBorder(focused ? Theme.foreground.opacity(0.35) : Theme.border, lineWidth: focused ? 1.5 : 1)
            }
        }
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
        default: StatusDot(color: Theme.subtle)
        }
    }
}

/// Session header: agents in the session, add another, and the honest label.
struct AgentStrip: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession
    let panes: [AgentPane]
    let focused: String

    var body: some View {
        HStack(spacing: 6) {
            ForEach(panes) { pane in
                Button { withAnimation(Motion.fade) { model.focusedPane[session.id] = pane.pane } } label: {
                    HStack(spacing: 6) {
                        PaneStatusDot(status: pane.status)
                        Text(pane.name).font(Theme.small.weight(pane.pane == focused ? .semibold : .regular))
                    }
                    .padding(.horizontal, 10).frame(height: 26)
                    .background(Capsule().fill(pane.pane == focused ? Theme.selected : .clear))
                }
                .buttonStyle(.plain)
            }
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
                    Label("Agent", systemImage: "plus").font(Theme.small.weight(.medium))
                        .padding(.horizontal, 10).frame(height: 26)
                        .background(Capsule().strokeBorder(Theme.pillBorder))
                }
                .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).fixedSize()
                .help("Add another agent working in the same copy (⌘T)")
                .disabled(panes.count >= 6 || model.inFlight.contains("add-agent"))
            }
            Spacer()
            Text(session.isActive ? "Shared working copy · keystrokes go to the focused agent" : "Replay of the recorded terminals")
                .font(Theme.caption).foregroundStyle(Theme.subtle)
            IsolationBadge(mode: session.isolationMode)
        }
        .padding(.horizontal, 12).frame(height: 40)
    }
}
