import SwiftUI

/// Jiggicons-inspired micro-animated SwiftUI symbol primitive (macOS 14+ safe).
struct JiggyIcon: View {
    enum Effect: Equatable {
        case none
        case wiggle
        case pulse
        case pop
        case spin
        case replace
    }

    let symbol: String
    var size: CGFloat = 13
    var weight: Font.Weight = .medium
    var effect: Effect = .none
    var active: Bool = true
    var trigger: Int = 0
    var tint: Color? = nil

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var hovering = false
    @State private var angle: Double = 0

    var body: some View {
        let base = Image(systemName: symbol)
            .font(.system(size: size, weight: weight))
            .foregroundStyle(tint ?? .primary)

        Group {
            switch effect {
            case .none:
                base
            case .wiggle:
                base
                    .rotationEffect(.degrees(!reduceMotion && hovering ? -8 : 0))
                    .scaleEffect(!reduceMotion && hovering ? 1.08 : 1)
                    .animation(.spring(duration: 0.28, bounce: 0.45), value: hovering)
                    .onHover { over in
                        hovering = over
                    }
            case .pulse:
                base
                    .symbolEffect(.pulse, isActive: active && !reduceMotion)
            case .pop:
                base
                    .symbolEffect(.bounce, value: trigger)
            case .spin:
                base
                    .rotationEffect(.degrees(angle))
                    .onAppear {
                        guard active, !reduceMotion else { return }
                        withAnimation(.linear(duration: 1.4).repeatForever(autoreverses: false)) {
                            angle = 360
                        }
                    }
                    .onChange(of: active) { _, running in
                        if running, !reduceMotion {
                            withAnimation(.linear(duration: 1.4).repeatForever(autoreverses: false)) {
                                angle = 360
                            }
                        } else {
                            withAnimation(.easeOut(duration: 0.2)) { angle = 0 }
                        }
                    }
            case .replace:
                base
                    .contentTransition(.symbolEffect(.replace))
            }
        }
    }
}

/// Crisp circular status indicator inspired by modern agentic timelines (hollow/pulsing/checked).
struct JiggyStatusRing: View {
    enum Kind: Equatable {
        case pending
        case running
        case completed
        case blocked
        case failed

        init(sessionState: String) {
            switch sessionState {
            case "running": self = .running
            case "approval_pending": self = .blocked
            case "completed", "succeeded": self = .completed
            case "failed", "cancelled", "canceled", "expired": self = .failed
            default: self = .pending
            }
        }

        init(paneStatus: String, exitCode: Int? = nil) {
            switch paneStatus {
            case "working", "running": self = .running
            case "idle", "blocked": self = .blocked
            case "done", "completed", "succeeded":
                if let code = exitCode, code != 0 {
                    self = .failed
                } else {
                    self = .completed
                }
            case "failed", "cancelled", "canceled": self = .failed
            default: self = .pending
            }
        }
    }

    let kind: Kind
    var size: CGFloat = 14
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var pulsing = false

    var body: some View {
        ZStack {
            switch kind {
            case .pending:
                Circle()
                    .strokeBorder(Theme.subtle.opacity(0.6), style: StrokeStyle(lineWidth: 1.35, dash: [2.2, 2.2]))
                    .frame(width: size, height: size)
            case .running:
                Circle()
                    .strokeBorder(Theme.foreground.opacity(pulsing ? 0.35 : 0.85), lineWidth: 1.4)
                    .frame(width: size, height: size)
                Circle()
                    .fill(Theme.foreground)
                    .frame(width: size * 0.42, height: size * 0.42)
                    .scaleEffect(pulsing ? 1.15 : 0.85)
                    .onAppear {
                        guard !reduceMotion else { return }
                        withAnimation(.easeInOut(duration: 0.85).repeatForever(autoreverses: true)) {
                            pulsing = true
                        }
                    }
            case .completed:
                Circle()
                    .fill(Theme.added)
                    .frame(width: size, height: size)
                Image(systemName: "checkmark")
                    .font(.system(size: size * 0.52, weight: .bold))
                    .foregroundStyle(.white)
            case .blocked:
                Circle()
                    .fill(Theme.amber.opacity(0.18))
                    .frame(width: size, height: size)
                Circle()
                    .strokeBorder(Theme.amber, lineWidth: 1.4)
                    .frame(width: size, height: size)
                Circle()
                    .fill(Theme.amber)
                    .frame(width: size * 0.38, height: size * 0.38)
            case .failed:
                Circle()
                    .fill(Theme.removed.opacity(0.16))
                    .frame(width: size, height: size)
                Image(systemName: "exclamationmark")
                    .font(.system(size: size * 0.54, weight: .bold))
                    .foregroundStyle(Theme.removed)
            }
        }
        .fixedSize()
    }
}

/// Compact monospace diff pill (`+N -M`) modeled on light-first IDE sidebars & tool rows.
struct DiffBadge: View {
    let added: Int
    let removed: Int

    var body: some View {
        if added > 0 || removed > 0 {
            HStack(spacing: 4) {
                if added > 0 {
                    Text("+\(added)")
                        .foregroundStyle(Theme.added)
                }
                if removed > 0 {
                    Text("-\(removed)")
                        .foregroundStyle(Theme.removed)
                }
            }
            .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
            .monospacedDigit()
            .padding(.horizontal, 5)
            .padding(.vertical, 2)
            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 4))
            .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(Theme.border.opacity(0.8)))
            .fixedSize()
        }
    }
}
