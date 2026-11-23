import AppKit
import OdessusKit
import SwiftUI

enum AppearanceMode: String, CaseIterable, Identifiable, Sendable {
    case system
    case light
    case dark

    var id: String { rawValue }

    var label: String {
        switch self {
        case .system: "Auto"
        case .light: "Light"
        case .dark: "Dark"
        }
    }

    var symbol: String {
        switch self {
        case .system: "circle.lefthalf.filled"
        case .light: "sun.max.fill"
        case .dark: "moon.fill"
        }
    }

    var next: AppearanceMode {
        switch self {
        case .system: .light
        case .light: .dark
        case .dark: .system
        }
    }

    var colorScheme: ColorScheme? {
        switch self {
        case .system: nil
        case .light: .light
        case .dark: .dark
        }
    }

    var nsAppearance: NSAppearance? {
        switch self {
        case .system: nil
        case .light: NSAppearance(named: .aqua)
        case .dark: NSAppearance(named: .darkAqua)
        }
    }
}

/// Apple-native refined neutral palette: crisp depth in Dark Mode, quiet porcelain in Light Mode.
enum Theme {
    static let background = dynamic(light: 0xFFFFFF, dark: 0x0D0D0F)
    static let sidebar = dynamic(light: 0xF5F5F7, dark: 0x121215)
    static let surface = dynamic(light: 0xEFEFF4, dark: 0x1A1A1F)
    static let hover = dynamic(light: 0xE8E8ED, dark: 0x1E1E24)
    static let selected = dynamic(light: 0xE2E2E8, dark: 0x24242A)
    static let border = dynamic(light: 0xE5E5EA, dark: 0x24242A)
    static let composer = dynamic(light: 0xFFFFFF, dark: 0x16161B)
    static let pill = dynamic(light: 0xF2F2F7, dark: 0x222229)
    static let pillHover = dynamic(light: 0xE5E5EA, dark: 0x2C2C34)
    static let pillBorder = dynamic(light: 0xD8D8DF, dark: 0x32323A)
    static let foreground = dynamic(light: 0x1D1D1F, dark: 0xF5F5F7)
    static let muted = dynamic(light: 0x6E6E73, dark: 0x98989D)
    static let subtle = dynamic(light: 0x8E8E93, dark: 0x636366)
    static let accent = dynamic(light: 0x007AFF, dark: 0x0A84FF)

    static let body = Font.system(size: 13)
    static let small = Font.system(size: 12)
    static let caption = Font.system(size: 11)
    static let mono = Font.system(size: 12, design: .monospaced)
    static let monoSmall = Font.system(size: 11, design: .monospaced)

    static func resolvedBackgroundNSColor(for scheme: ColorScheme) -> NSColor {
        rgb(scheme == .dark ? 0x0D0D0F : 0xFFFFFF)
    }

    static func resolvedForegroundNSColor(for scheme: ColorScheme) -> NSColor {
        rgb(scheme == .dark ? 0xF5F5F7 : 0x1D1D1F)
    }

    static func resolvedCaretNSColor(for scheme: ColorScheme) -> NSColor {
        rgb(scheme == .dark ? 0x98989D : 0x6E6E73)
    }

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

/// Lets the hidden-title-bar window be dragged from empty chrome and syncs appearance.
struct WindowChrome: NSViewRepresentable {
    @Environment(AppModel.self) private var model
    @Environment(\.colorScheme) private var colorScheme

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        let mode = model.appearanceMode
        let scheme = colorScheme
        DispatchQueue.main.async {
            apply(to: view.window, mode: mode, scheme: scheme)
        }
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        let mode = model.appearanceMode
        let scheme = colorScheme
        DispatchQueue.main.async {
            apply(to: nsView.window, mode: mode, scheme: scheme)
        }
    }

    private func apply(to window: NSWindow?, mode: AppearanceMode, scheme: ColorScheme) {
        guard let window else { return }
        window.isMovableByWindowBackground = true
        window.titlebarAppearsTransparent = true
        window.appearance = mode.nsAppearance
        window.backgroundColor = Theme.resolvedBackgroundNSColor(for: scheme)
    }
}
