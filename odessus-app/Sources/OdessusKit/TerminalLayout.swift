import Foundation

public struct GridDim: Equatable, Sendable {
    public let columns: Int
    public let rows: Int

    public init(columns: Int, rows: Int) {
        self.columns = columns
        self.rows = rows
    }
}

/// Herdr-style responsive terminal pane grid calculator.
public enum PaneGridDimensions {
    public static func calculate(count: Int, aspectRatio: Double = 1.6) -> GridDim {
        guard count > 0 else { return GridDim(columns: 0, rows: 0) }
        switch count {
        case 1:
            return GridDim(columns: 1, rows: 1)
        case 2:
            return aspectRatio < 1.0
                ? GridDim(columns: 1, rows: 2)
                : GridDim(columns: 2, rows: 1)
        case 3:
            return aspectRatio > 2.2
                ? GridDim(columns: 3, rows: 1)
                : GridDim(columns: 2, rows: 2)
        case 4:
            return GridDim(columns: 2, rows: 2)
        case 5...6:
            return aspectRatio < 1.1
                ? GridDim(columns: 2, rows: 3)
                : GridDim(columns: 3, rows: 2)
        default:
            let cols = max(1, Int(ceil(sqrt(Double(count) * max(aspectRatio, 0.5)))))
            let rows = max(1, Int(ceil(Double(count) / Double(cols))))
            return GridDim(columns: cols, rows: rows)
        }
    }

    /// Number of panes in each row so the final row expands naturally when odd.
    public static func rowCounts(total: Int, dim: GridDim) -> [Int] {
        guard total > 0, dim.columns > 0 else { return [] }
        var remaining = total
        var result: [Int] = []
        while remaining > 0 {
            let take = min(dim.columns, remaining)
            result.append(take)
            remaining -= take
        }
        return result
    }
}
