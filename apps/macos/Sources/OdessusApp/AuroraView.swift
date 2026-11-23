import SwiftUI

/// Iridescent pastel pixel-wave horizon inspired by the Ghost/Night visual system
/// (`Dusk #4E527C → Blush #FF9F86 → Peach #FFC48A → Lime #F4E97A → Mint #8FDBEE → Sky #8FC6FF`).
struct IridescentAuroraWave: View {
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private static let stops: [(r: Double, g: Double, b: Double)] = [
        (78 / 255, 82 / 255, 124 / 255),   // Dusk
        (255 / 255, 159 / 255, 134 / 255), // Blush
        (255 / 255, 196 / 255, 138 / 255), // Peach
        (244 / 255, 233 / 255, 122 / 255), // Lime
        (143 / 255, 219 / 255, 238 / 255), // Mint
        (143 / 255, 198 / 255, 255 / 255), // Sky
    ]

    var body: some View {
        Group {
            if reduceMotion {
                waveCanvas(phase: 0)
            } else {
                TimelineView(.animation(minimumInterval: 1.0 / 24.0)) { context in
                    let phase = context.date.timeIntervalSinceReferenceDate * 0.45
                    waveCanvas(phase: phase)
                }
            }
        }
        .overlay(alignment: .top) {
            LinearGradient(
                colors: [Theme.background, Theme.background.opacity(0.65), .clear],
                startPoint: .top,
                endPoint: .bottom
            )
            .frame(height: 110)
        }
        .allowsHitTesting(false)
    }

    private func waveCanvas(phase: Double) -> some View {
        let baseOpacity = colorScheme == .dark ? 0.85 : 0.42
        return ZStack(alignment: .bottom) {
            // Soft ambient horizon glow behind the micro-grid
            LinearGradient(
                colors: [
                    Theme.dusk.opacity(0.28),
                    Theme.blush.opacity(0.32),
                    Theme.peach.opacity(0.32),
                    Theme.mint.opacity(0.32),
                    Theme.sky.opacity(0.30),
                ],
                startPoint: .leading,
                endPoint: .trailing
            )
            .mask(
                LinearGradient(
                    colors: [.clear, .white.opacity(0.6), .white],
                    startPoint: .top,
                    endPoint: .bottom
                )
            )
            .blur(radius: 36)
            .opacity(baseOpacity * 0.75)

            Canvas { ctx, size in
                let pitch: CGFloat = 5.0
                let dotW: CGFloat = 3.2
                let dotH: CGFloat = 3.6
                let cols = Int(size.width / pitch) + 1
                let rows = Int(size.height / pitch) + 1

                for col in 0..<cols {
                    let x = CGFloat(col) * pitch
                    let u = Double(x) / max(Double(size.width), 1.0)
                    let wave = 0.42
                        + 0.14 * sin(u * .pi * 2.2 + phase)
                        + 0.08 * cos(u * .pi * 4.5 - phase * 0.7)
                    let crestY = size.height * (1.0 - CGFloat(wave))
                    let hueColor = Self.interpolatedColor(at: (u + sin(phase * 0.2) * 0.08).truncatingRemainder(dividingBy: 1.0))

                    for row in 0..<rows {
                        let y = CGFloat(row) * pitch
                        guard y >= crestY - 12 else { continue }
                        let depth = Double((y - (crestY - 12)) / max(size.height - (crestY - 12), 1))
                        // Brightest along the undulating crest, softening smoothly at the bottom edge
                        let crestGlow = exp(-pow((depth - 0.16) * 3.8, 2))
                        let bodyAlpha = (0.18 + crestGlow * 0.72) * (1.0 - depth * 0.45) * baseOpacity
                        guard bodyAlpha > 0.02 else { continue }
                        let rect = CGRect(x: x, y: y, width: dotW, height: dotH)
                        ctx.fill(
                            Path(roundedRect: rect, cornerRadius: 0.8),
                            with: .color(hueColor.opacity(min(bodyAlpha, 0.92)))
                        )
                    }
                }
            }
        }
    }

    private static func interpolatedColor(at rawU: Double) -> Color {
        let u = rawU < 0 ? rawU + 1 : rawU
        let scaled = u * Double(stops.count - 1)
        let idx = min(max(Int(scaled), 0), stops.count - 2)
        let frac = scaled - Double(idx)
        let a = stops[idx]
        let b = stops[idx + 1]
        return Color(
            red: a.r + (b.r - a.r) * frac,
            green: a.g + (b.g - a.g) * frac,
            blue: a.b + (b.b - a.b) * frac
        )
    }
}
