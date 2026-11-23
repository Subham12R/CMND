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

/// Apple-native porcelain-and-white palette (Light-first) with balanced Obsidian Dark mode.
enum Theme {
    static let shell = dynamic(light: 0xF4F4F7, dark: 0x0D0D10)
    static let background = dynamic(light: 0xFFFFFF, dark: 0x141418)
    static let sidebar = dynamic(light: 0xF4F4F7, dark: 0x0D0D10)
    static let surface = dynamic(light: 0xF4F4F7, dark: 0x1C1C22)
    static let hover = dynamic(light: 0xEAEAF0, dark: 0x24242C)
    static let selected = dynamic(light: 0xFFFFFF, dark: 0x262630)
    static let hairline = dynamic(light: 0x000000, lightAlpha: 0.055, dark: 0xFFFFFF, darkAlpha: 0.06)
    static let border = dynamic(light: 0x000000, lightAlpha: 0.08, dark: 0xFFFFFF, darkAlpha: 0.08)
    static let composer = dynamic(light: 0xF6F6F9, dark: 0x1D1D24)
    static let pill = dynamic(light: 0xEFEFF4, dark: 0x24242D)
    static let pillHover = dynamic(light: 0xE5E5EC, dark: 0x2D2D38)
    static let pillBorder = dynamic(light: 0x000000, lightAlpha: 0.06, dark: 0xFFFFFF, darkAlpha: 0.07)
    static let foreground = dynamic(light: 0x18181B, dark: 0xF4F4F6)
    static let muted = dynamic(light: 0x63636E, dark: 0x9A9AA6)
    static let subtle = dynamic(light: 0x8E8E99, dark: 0x676773)
    static let accent = dynamic(light: 0x2563EB, dark: 0x3B82F6)
    static let added = dynamic(light: 0x16A34A, dark: 0x22C55E)
    static let removed = dynamic(light: 0xDC2626, dark: 0xEF4444)
    static let amber = dynamic(light: 0xD97706, dark: 0xF59E0B)

    static let body = Font.system(size: 13)
    static let small = Font.system(size: 12)
    static let caption = Font.system(size: 11)
    static let mono = Font.system(size: 12, design: .monospaced)
    static let monoSmall = Font.system(size: 11, design: .monospaced)

    static func resolvedShellNSColor(for scheme: ColorScheme) -> NSColor {
        rgb(scheme == .dark ? 0x0D0D10 : 0xF4F4F7)
    }

    static func resolvedBackgroundNSColor(for scheme: ColorScheme) -> NSColor {
        rgb(scheme == .dark ? 0x141418 : 0xFFFFFF)
    }

    static func resolvedForegroundNSColor(for scheme: ColorScheme) -> NSColor {
        rgb(scheme == .dark ? 0xF4F4F6 : 0x18181B)
    }

    static func resolvedCaretNSColor(for scheme: ColorScheme) -> NSColor {
        rgb(scheme == .dark ? 0x9A9AA6 : 0x63636E)
    }

    static func displayMode(_ mode: String) -> String {
        switch mode {
        case "trusted_host": "This Mac"
        case "docker": "Docker"
        case "docker_sandbox": "Docker Sandbox"
        case "apple_virtualization": "Apple MicroVM"
        case "firecracker": "Firecracker VM"
        case "wasmtime": "Wasm Sandbox"
        case "hyperv", "wsl2": "VM (\(mode))"
        default: mode.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }

    private static func dynamic(light: UInt32, lightAlpha: CGFloat = 1, dark: UInt32, darkAlpha: CGFloat = 1) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
                ? rgb(dark, alpha: darkAlpha)
                : rgb(light, alpha: lightAlpha)
        })
    }

    private static func rgb(_ hex: UInt32, alpha: CGFloat = 1) -> NSColor {
        NSColor(
            srgbRed: CGFloat((hex >> 16) & 0xFF) / 255,
            green: CGFloat((hex >> 8) & 0xFF) / 255,
            blue: CGFloat(hex & 0xFF) / 255,
            alpha: alpha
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
            Image(systemName: description.isStrong ? "lock.fill" : description.strength == .none ? "laptopcomputer" : "shippingbox")
                .font(.system(size: 9, weight: .semibold))
            Text(Theme.displayMode(mode)).lineLimit(1)
        }
        .fixedSize()
        .font(Theme.caption.weight(.medium))
        .foregroundStyle(tint)
        .padding(.horizontal, 8)
        .padding(.vertical, 3)
        .background(tint.opacity(0.11), in: Capsule())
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

/// Clean porcelain-elevated selection pill (Linear / Conductor style).
struct RowButtonStyle: ButtonStyle {
    var isSelected = false
    @State private var hovering = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .contentShape(Rectangle())
            .background(
                RoundedRectangle(cornerRadius: 9)
                    .fill(isSelected ? Theme.selected : hovering || configuration.isPressed ? Theme.hover : .clear)
            )
            .shadow(color: isSelected ? .black.opacity(0.03) : .clear, radius: 3, y: 1)
            .onHover { hovering = $0 }
    }
}

/// Small borderless icon button for headers with subtle spring hover micro-motion.
struct IconButton: View {
    let symbol: String
    let help: String
    let action: () -> Void
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            JiggyIcon(symbol: symbol, size: 12, effect: .wiggle, tint: hovering ? Theme.foreground : Theme.muted)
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
        window.backgroundColor = Theme.resolvedShellNSColor(for: scheme)
    }
}
