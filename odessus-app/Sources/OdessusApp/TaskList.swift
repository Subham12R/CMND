import OdessusKit
import SwiftUI

/// Native port of the "AI task list" design: tick boxes that draw themselves,
/// finished rows that go quiet, and one travelling underline on the live row.
/// The header count is derived from the rows so it can never drift from them.
struct TaskList: View {
    let label: String
    let steps: [SessionStep]

    var body: some View {
        let progress = SessionSteps.progress(steps)
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .firstTextBaseline) {
                Text(label).font(Theme.body.weight(.medium))
                Spacer()
                Text("\(progress.done)/\(progress.total)")
                    .font(Theme.caption).monospacedDigit().foregroundStyle(Theme.muted)
            }
            .padding(.bottom, 6)
            ForEach(steps) { step in
                TaskRow(step: step, depth: 0)
                ForEach(step.children) { TaskRow(step: $0, depth: 1) }
            }
        }
        .padding(12)
        .background(Theme.background, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Theme.border))
    }
}

private enum TaskPalette {
    // oklch(72% 0.17 150) and oklch(63% 0.21 25) from the source design.
    static let success = Color(red: 0.30, green: 0.75, blue: 0.43)
    static let danger = Color(red: 0.88, green: 0.29, blue: 0.27)
}

private struct TaskRow: View {
    let step: SessionStep
    let depth: Int
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let isDone = step.status == .done
        HStack(alignment: .top, spacing: 8) {
            TaskBox(status: step.status)
                .padding(.top, 2)
            Text(step.label)
                .font(Theme.body)
                .frame(maxWidth: .infinity, alignment: .leading)
            if let note = step.note {
                Text(note).font(Theme.caption).monospacedDigit().foregroundStyle(Theme.muted)
                    .lineLimit(1)
            }
        }
        .padding(.vertical, 4)
        .overlay(alignment: .bottom) {
            if step.status == .running && !reduceMotion { TravellingUnderline() }
        }
        .padding(.leading, CGFloat(depth) * 20)
        // Finished rows settle a point and lose contrast so the live row leads.
        .opacity(isDone ? 0.65 : 1)
        .offset(y: isDone && !reduceMotion ? 1 : 0)
        .animation(reduceMotion ? nil : .spring(duration: 0.25, bounce: 0.1), value: step.status)
    }
}

private struct TaskBox: View {
    let status: SessionStep.Status
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        let stroke: Color = switch status {
        case .done: TaskPalette.success
        case .failed: TaskPalette.danger
        default: Theme.muted
        }
        ZStack {
            RoundedRectangle(cornerRadius: 3.5)
                .fill(TaskPalette.success.opacity(status == .done ? 0.12 : 0))
            RoundedRectangle(cornerRadius: 3.5)
                .strokeBorder(stroke, lineWidth: 1.4)
            if status == .done {
                DrawnMark(shape: CheckMark(), color: TaskPalette.success)
            } else if status == .failed {
                DrawnMark(shape: CrossMark(), color: TaskPalette.danger)
            }
        }
        .frame(width: 12, height: 12)
        .frame(width: 14, height: 14)
        .animation(reduceMotion ? nil : .easeOut(duration: 0.2), value: status)
    }
}

/// Draws its stroke on appear: ticking the box, not a state that was always there.
private struct DrawnMark<S: Shape>: View {
    let shape: S
    let color: Color
    @State private var progress: CGFloat = 0
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        shape
            .trim(from: 0, to: progress)
            .stroke(color, style: StrokeStyle(lineWidth: 1.8, lineCap: .round, lineJoin: .round))
            .onAppear {
                if reduceMotion { progress = 1; return }
                withAnimation(.timingCurve(0.23, 1, 0.32, 1, duration: 0.2)) { progress = 1 }
            }
    }
}

/// Paths are in the source's 14-unit box, offset by its 1-unit inset.
private struct CheckMark: Shape {
    func path(in rect: CGRect) -> Path {
        let s = rect.width / 12
        var path = Path()
        path.move(to: CGPoint(x: 2.5 * s, y: 6.5 * s))
        path.addLine(to: CGPoint(x: 5 * s, y: 9 * s))
        path.addLine(to: CGPoint(x: 9.5 * s, y: 3.5 * s))
        return path
    }
}

private struct CrossMark: Shape {
    func path(in rect: CGRect) -> Path {
        let s = rect.width / 12
        var path = Path()
        path.move(to: CGPoint(x: 4 * s, y: 4 * s))
        path.addLine(to: CGPoint(x: 8 * s, y: 8 * s))
        path.move(to: CGPoint(x: 8 * s, y: 4 * s))
        path.addLine(to: CGPoint(x: 4 * s, y: 8 * s))
        return path
    }
}

/// One moving thing at a time makes "which step is live" readable at a glance.
private struct TravellingUnderline: View {
    @State private var phase: CGFloat = 0

    var body: some View {
        GeometryReader { proxy in
            let width = proxy.size.width
            LinearGradient(colors: [.clear, Theme.foreground, .clear], startPoint: .leading, endPoint: .trailing)
                .frame(width: width * 0.5, height: 1)
                .offset(x: -width * 0.5 + phase * width * 1.5)
        }
        .frame(height: 1)
        .opacity(0.5)
        .clipped()
        .onAppear {
            withAnimation(.timingCurve(0.645, 0.045, 0.355, 1, duration: 1.4).repeatForever(autoreverses: false)) {
                phase = 1
            }
        }
    }
}
