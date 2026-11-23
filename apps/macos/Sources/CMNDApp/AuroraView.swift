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
        .mask(
            LinearGradient(
                stops: [
                    .init(color: .clear, location: 0.0),
                    .init(color: .white.opacity(0.25), location: 0.18),
                    .init(color: .white.opacity(0.75), location: 0.42),
                    .init(color: .white, location: 0.68),
                    .init(color: .white.opacity(0.88), location: 1.0),
                ],
                startPoint: .top,
                endPoint: .bottom
            )
        )
        .mask(
            LinearGradient(
                stops: [
                    .init(color: .clear, location: 0.0),
                    .init(color: .white, location: 0.08),
                    .init(color: .white, location: 0.92),
                    .init(color: .clear, location: 1.0),
                ],
                startPoint: .leading,
                endPoint: .trailing
            )
        )
        .allowsHitTesting(false)
    }

    private func waveCanvas(phase: Double) -> some View {
        let baseOpacity = colorScheme == .dark ? 0.85 : 0.42
        return ZStack(alignment: .bottom) {
            // Soft ambient horizon glow behind the micro-grid
            LinearGradient(
                colors: [
                    Theme.dusk.opacity(0.32),
                    Theme.blush.opacity(0.38),
                    Theme.peach.opacity(0.38),
                    Theme.lime.opacity(0.32),
                    Theme.mint.opacity(0.38),
                    Theme.sky.opacity(0.34),
                ],
                startPoint: .leading,
                endPoint: .trailing
            )
            .mask(
                LinearGradient(
                    colors: [.clear, .white.opacity(0.55), .white],
                    startPoint: .top,
                    endPoint: .bottom
                )
            )
            .blur(radius: 44)
            .opacity(baseOpacity * 0.85)

            Canvas { ctx, size in
                let pitch: CGFloat = 4.6
                let dotW: CGFloat = 2.9
                let dotH: CGFloat = 3.3
                let cols = Int(size.width / pitch) + 1
                let rows = Int(size.height / pitch) + 1

                for col in 0..<cols {
                    let x = CGFloat(col) * pitch
                    let u = Double(x) / max(Double(size.width), 1.0)
                    let wave = 0.44
                        + 0.13 * sin(u * .pi * 2.1 + phase)
                        + 0.07 * cos(u * .pi * 4.3 - phase * 0.65)
                    let crestY = size.height * (1.0 - CGFloat(wave))
                    let hueColor = Self.interpolatedColor(at: (u + sin(phase * 0.18) * 0.06).truncatingRemainder(dividingBy: 1.0))

                    for row in 0..<rows {
                        let y = CGFloat(row) * pitch
                        // Feather 28pt above the crest so the top edge dissolves seamlessly into Night/Ghost
                        let distance = Double(y - (crestY - 28))
                        guard distance >= 0 else { continue }
                        let span = max(Double(size.height - (crestY - 28)), 1.0)
                        let depth = min(max(distance / span, 0.0), 1.0)
                        // Smooth cubic fade-in across the top 24% of the wave crest
                        let topFeather = min(max(depth / 0.24, 0.0), 1.0)
                        let smoothTop = topFeather * topFeather * (3.0 - 2.0 * topFeather)
                        let crestGlow = exp(-pow((depth - 0.24) * 3.2, 2))
                        let bottomFade = 1.0 - pow(depth, 1.6) * 0.42
                        let bodyAlpha = smoothTop * (0.14 + crestGlow * 0.74) * bottomFade * baseOpacity
                        guard bodyAlpha > 0.015 else { continue }
                        let rect = CGRect(x: x, y: y, width: dotW, height: dotH)
                        ctx.fill(
                            Path(roundedRect: rect, cornerRadius: 0.9),
                            with: .color(hueColor.opacity(min(bodyAlpha, 0.90)))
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
