import AppKit
import SwiftUI

// Shared controls: buttons, fields and sheet chrome with consistent motion.

enum Motion {
    static let snappy = Animation.snappy(duration: 0.25)
    static let spring = Animation.spring(duration: 0.35, bounce: 0.12)
    static let fade = Animation.easeOut(duration: 0.18)
}

struct ActionButtonStyle: ButtonStyle {
    enum Kind { case primary, secondary, danger, quiet }
    var kind: Kind = .secondary
    @Environment(\.isEnabled) private var isEnabled
    @State private var hovering = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(Theme.body.weight(.medium))
            .foregroundStyle(foreground)
            .padding(.horizontal, 12)
            .frame(height: 30)
            .background(RoundedRectangle(cornerRadius: 8).fill(background(pressed: configuration.isPressed)))
            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(border))
            .scaleEffect(configuration.isPressed ? 0.97 : 1)
            .opacity(isEnabled ? 1 : 0.45)
            .animation(Motion.fade, value: configuration.isPressed)
            .animation(Motion.fade, value: hovering)
            .onHover { hovering = $0 }
            .contentShape(Rectangle())
    }

    private var foreground: Color {
        switch kind {
        case .primary: Theme.background
        case .danger: .white
        default: Theme.foreground
        }
    }

    private func background(pressed: Bool) -> Color {
        let lift = (hovering && isEnabled) || pressed
        switch kind {
        case .primary: return Theme.foreground.opacity(lift ? 0.85 : 1)
        case .danger: return Color.red.opacity(lift ? 0.75 : 0.65)
        case .secondary: return lift ? Theme.pillHover : Theme.pill
        case .quiet: return lift ? Theme.hover : .clear
        }
    }

    private var border: Color {
        switch kind {
        case .secondary: Theme.pillBorder
        default: .clear
        }
    }
}

extension ButtonStyle where Self == ActionButtonStyle {
    static var primaryAction: ActionButtonStyle { ActionButtonStyle(kind: .primary) }
    static var secondaryAction: ActionButtonStyle { ActionButtonStyle(kind: .secondary) }
    static var dangerAction: ActionButtonStyle { ActionButtonStyle(kind: .danger) }
    static var quietAction: ActionButtonStyle { ActionButtonStyle(kind: .quiet) }
}

/// Flat bordered text field matching the theme.
struct FieldStyle: ViewModifier {
    @FocusState private var focused: Bool

    func body(content: Content) -> some View {
        content
            .textFieldStyle(.plain)
            .font(Theme.body)
            .padding(.horizontal, 10)
            .frame(height: 32)
            .background(RoundedRectangle(cornerRadius: 8).fill(Theme.pill))
            .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(focused ? Theme.foreground.opacity(0.35) : Theme.pillBorder))
            .focused($focused)
            .animation(Motion.fade, value: focused)
    }
}

extension View {
    func themedField() -> some View { modifier(FieldStyle()) }
}

struct FieldLabel: View {
    let text: String
    var trailing: String?

    var body: some View {
        HStack {
            Text(text).font(Theme.small.weight(.medium)).foregroundStyle(Theme.muted)
            Spacer()
            if let trailing { Text(trailing).font(Theme.caption).foregroundStyle(Theme.subtle).monospacedDigit() }
        }
    }
}

/// Common frame for every sheet: title, optional subtitle, body, footer.
struct SheetChrome<Content: View, Footer: View>: View {
    let title: String
    var subtitle: String?
    var symbol: String?
    var tint: Color = Theme.foreground
    @ViewBuilder var content: Content
    @ViewBuilder var footer: Footer

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top, spacing: 12) {
                if let symbol {
                    Image(systemName: symbol)
                        .font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(tint)
                        .frame(width: 32, height: 32)
                        .background(tint.opacity(0.12), in: RoundedRectangle(cornerRadius: 8))
                }
                VStack(alignment: .leading, spacing: 3) {
                    Text(title).font(.system(size: 15, weight: .semibold))
                    if let subtitle {
                        Text(subtitle).font(Theme.small).foregroundStyle(Theme.muted)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
            }
            .padding(20)
            VStack(alignment: .leading, spacing: 14) { content }
                .padding(.horizontal, 20)
                .padding(.bottom, 18)
            HLine()
            HStack(spacing: 8) { footer }
                .padding(.horizontal, 20)
                .padding(.vertical, 14)
        }
        .foregroundStyle(Theme.foreground)
        .background(Theme.background)
    }
}

/// Picks a directory with the system open panel.
@MainActor
func chooseDirectory(startingAt path: String?) -> String? {
    let panel = NSOpenPanel()
    panel.canChooseDirectories = true
    panel.canChooseFiles = false
    panel.allowsMultipleSelection = false
    panel.prompt = "Choose"
    if let path { panel.directoryURL = URL(fileURLWithPath: path) }
    return panel.runModal() == .OK ? panel.url?.path : nil
}

@MainActor
func chooseExecutable() -> String? {
    let panel = NSOpenPanel()
    panel.canChooseDirectories = false
    panel.canChooseFiles = true
    panel.allowsMultipleSelection = false
    panel.treatsFilePackagesAsDirectories = true
    panel.prompt = "Add agent"
    return panel.runModal() == .OK ? panel.url?.path : nil
}

/// Bottom-trailing stack of transient notices.
struct ToastStack: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        VStack(alignment: .trailing, spacing: 8) {
            ForEach(model.toasts) { toast in
                ToastView(toast: toast) { model.dismiss(toast.id) }
                    .transition(.asymmetric(
                        insertion: .move(edge: .bottom).combined(with: .opacity),
                        removal: .opacity.combined(with: .scale(scale: 0.96))
                    ))
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottomTrailing)
        .allowsHitTesting(!model.toasts.isEmpty)
    }
}

struct ToastView: View {
    let toast: Toast
    let dismiss: () -> Void

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: symbol).font(.system(size: 13, weight: .semibold)).foregroundStyle(tint)
                .padding(.top, 1)
            VStack(alignment: .leading, spacing: 2) {
                Text(toast.title).font(Theme.body.weight(.medium))
                if let detail = toast.detail, !detail.isEmpty {
                    Text(detail).font(Theme.small).foregroundStyle(Theme.muted).lineLimit(3)
                        .textSelection(.enabled)
                }
            }
            Spacer(minLength: 8)
            Button(action: dismiss) {
                Image(systemName: "xmark").font(.system(size: 9, weight: .bold)).foregroundStyle(Theme.subtle)
            }
            .buttonStyle(.plain)
        }
        .padding(12)
        .frame(width: 320, alignment: .leading)
        .background(Theme.composer, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Theme.border))
        .shadow(color: .black.opacity(0.25), radius: 16, y: 8)
    }

    private var symbol: String {
        switch toast.kind {
        case .success: "checkmark.circle.fill"
        case .info: "info.circle.fill"
        case .failure: "exclamationmark.triangle.fill"
        }
    }

    private var tint: Color {
        switch toast.kind {
        case .success: .green
        case .info: .blue
        case .failure: .orange
        }
    }
}
