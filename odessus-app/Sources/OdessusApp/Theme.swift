import AppKit
import OdessusKit
import SwiftUI

/// Flat, neutral palette in the spirit of T3 Code: near-black surfaces, hairline
/// borders, one quiet text hierarchy. Every token adapts to light and dark.
enum Theme {
    static let background = dynamic(light: 0xFFFFFF, dark: 0x111111)
    static let sidebar = dynamic(light: 0xF7F7F7, dark: 0x0B0B0B)
    static let surface = dynamic(light: 0xF2F2F2, dark: 0x1A1A1A)
    static let hover = dynamic(light: 0xEDEDED, dark: 0x171717)
    static let selected = dynamic(light: 0xE6E6E6, dark: 0x1F1F1F)
    static let border = dynamic(light: 0xE5E5E5, dark: 0x232323)
    static let composer = dynamic(light: 0xFFFFFF, dark: 0x18181C)
    static let pill = dynamic(light: 0xF3F3F6, dark: 0x26262C)
    static let pillHover = dynamic(light: 0xEAEAF0, dark: 0x2D2D34)
    static let pillBorder = dynamic(light: 0xE2E2E7, dark: 0x303036)
    static let foreground = dynamic(light: 0x171717, dark: 0xEDEDED)
    static let muted = dynamic(light: 0x737373, dark: 0x8F8F8F)
    static let subtle = dynamic(light: 0xA3A3A3, dark: 0x5C5C5C)

    static let body = Font.system(size: 13)
    static let small = Font.system(size: 12)
    static let caption = Font.system(size: 11)
    static let mono = Font.system(size: 12, design: .monospaced)
    static let monoSmall = Font.system(size: 11, design: .monospaced)

    private static func dynamic(light: UInt32, dark: UInt32) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? rgb(dark) : rgb(light)
        })
    }

    private static func rgb(_ hex: UInt32) -> NSColor {
        NSColor(
            srgbRed: CGFloat((hex >> 16) & 0xFF) / 255,
            green: CGFloat((hex >> 8) & 0xFF) / 255,
            blue: CGFloat(hex & 0xFF) / 255,
            alpha: 1
        )
    }
}

/// Session state as a small coloured word, like T3 Code's thread status.
struct StateStyle {
    let title: String
    let color: Color

    init(_ state: String) {
        switch state {
        case "running": (title, color) = ("Working", .blue)
        case "approval_pending": (title, color) = ("Needs approval", .orange)
        case "queued": (title, color) = ("Queued", Theme.muted)
        case "succeeded", "completed": (title, color) = ("Completed", .green)
        case "failed": (title, color) = ("Failed", .red)
        case "cancelled", "canceled": (title, color) = ("Cancelled", Theme.muted)
        default: (title, color) = (state.replacingOccurrences(of: "_", with: " ").capitalized, Theme.muted)
        }
    }
}

struct StatusDot: View {
    let color: Color
    var pulsing = false
    @State private var dim = false

    var body: some View {
        Circle()
            .fill(color)
            .frame(width: 6, height: 6)
            .opacity(pulsing && dim ? 0.35 : 1)
            .onAppear {
                guard pulsing else { return }
                withAnimation(.easeInOut(duration: 0.9).repeatForever()) { dim = true }
            }
    }
}

/// Honest isolation label. A weaker mode is never styled as safe.
struct IsolationBadge: View {
    let mode: String

    var body: some View {
        let description = IsolationLabel.describe(mode)
        let tint = color(description.strength)
        HStack(spacing: 5) {
            Image(systemName: description.isStrong ? "lock.fill" : description.strength == .none ? "exclamationmark.triangle.fill" : "shippingbox")
                .font(.system(size: 9, weight: .semibold))
            Text(description.title).lineLimit(1)
        }
        .fixedSize()
        .font(Theme.caption.weight(.medium))
        .foregroundStyle(tint)
        .padding(.horizontal, 7)
        .padding(.vertical, 3)
        .background(tint.opacity(0.1), in: RoundedRectangle(cornerRadius: 5))
        .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(tint.opacity(0.18)))
    }

    private func color(_ strength: IsolationDescription.Strength) -> Color {
        switch strength {
        case .none: .orange
        case .bounded: .teal
        case .container: .blue
        case .microVM: .green
        }
    }
}

/// Plain row with T3-style hover and selection fills.
struct RowButtonStyle: ButtonStyle {
    var isSelected = false
    @State private var hovering = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .contentShape(Rectangle())
            .background(
                RoundedRectangle(cornerRadius: 6)
                    .fill(isSelected ? Theme.selected : hovering || configuration.isPressed ? Theme.hover : .clear)
            )
            .onHover { hovering = $0 }
    }
}

/// Small borderless icon button for headers.
struct IconButton: View {
    let symbol: String
    let help: String
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.system(size: 12, weight: .medium))
                .foregroundStyle(Theme.muted)
                .frame(width: 26, height: 26)
                .background(RoundedRectangle(cornerRadius: 6).fill(hovering ? Theme.hover : .clear))
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .help(help)
    }
}

/// Lets the hidden-title-bar window be dragged from empty chrome.
struct WindowChrome: NSViewRepresentable {
    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        DispatchQueue.main.async {
            guard let window = view.window else { return }
            window.isMovableByWindowBackground = true
            window.titlebarAppearsTransparent = true
            window.backgroundColor = NSColor(Theme.background)
        }
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {}
}
