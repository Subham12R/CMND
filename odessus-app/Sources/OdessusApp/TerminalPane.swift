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
    let live: Bool

    func makeCoordinator() -> TerminalBridge {
        TerminalBridge(sessionId: sessionId, model: model)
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
        DispatchQueue.main.async { view.window?.makeFirstResponder(view) }
        return view
    }

    func updateNSView(_ view: TerminalView, context: Context) {
        context.coordinator.setLive(live)
    }

    static func dismantleNSView(_ view: TerminalView, coordinator: TerminalBridge) {
        coordinator.stop()
    }
}

/// Pumps bytes between the control plane and the terminal view.
@MainActor
final class TerminalBridge: NSObject, TerminalViewDelegate {
    let sessionId: String
    private weak var model: AppModel?
    private weak var view: TerminalView?
    private var cursor = 0
    private var poller: Task<Void, Never>?
    private var pendingInput = Data()
    private var sending = false
    private var lastSize: (Int, Int)?
    private(set) var ended = false

    init(sessionId: String, model: AppModel) {
        self.sessionId = sessionId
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
                let page = try await client.terminalRead(sessionId: sessionId, cursor: cursor)
                guard page.isReady else {
                    view?.feed(text: "\r\n\u{1b}[33m[\(page.reason ?? "terminal unavailable")]\u{1b}[0m\r\n")
                    return
                }
                let bytes = page.bytes
                if !bytes.isEmpty {
                    view?.feed(byteArray: ArraySlice([UInt8](bytes)))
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
        Task { [weak self] in
            let result = try? await client.terminalWrite(sessionId: self?.sessionId ?? "", data: chunk)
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
            let id = sessionId
            Task { _ = try? await client.terminalResize(sessionId: id, cols: min(newCols, 500), rows: min(newRows, 300)) }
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

/// Session page for terminal sessions: the agent's UI plus a slim status bar.
struct TerminalSessionView: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession

    var body: some View {
        VStack(spacing: 0) {
            TerminalPane(sessionId: session.id, live: session.isActive)
                .id(session.id)
                .padding(.leading, 12).padding(.top, 8)
                .background(Theme.background)
            HLine()
            HStack(spacing: 10) {
                StatusDot(color: StateStyle(session.state).color, pulsing: session.state == "running")
                Text(session.isActive ? "Live terminal · keystrokes go to the agent" : "Replay of the recorded terminal")
                    .font(Theme.caption).foregroundStyle(Theme.muted)
                Spacer()
                IsolationBadge(mode: session.isolationMode)
            }
            .padding(.horizontal, 14).frame(height: 32)
        }
    }
}
