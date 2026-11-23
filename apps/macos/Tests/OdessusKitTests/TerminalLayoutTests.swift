import XCTest
@testable import OdessusKit

final class TerminalLayoutTests: XCTestCase {
    func testZeroOrNegativeReturnsEmptyGrid() {
        XCTAssertEqual(PaneGridDimensions.calculate(count: 0), GridDim(columns: 0, rows: 0))
        XCTAssertEqual(PaneGridDimensions.calculate(count: -2), GridDim(columns: 0, rows: 0))
        XCTAssertEqual(PaneGridDimensions.rowCounts(total: 0, dim: GridDim(columns: 1, rows: 1)), [])
    }

    func testStandardAspectRatioGridCounts() {
        XCTAssertEqual(PaneGridDimensions.calculate(count: 1, aspectRatio: 1.6), GridDim(columns: 1, rows: 1))
        XCTAssertEqual(PaneGridDimensions.calculate(count: 2, aspectRatio: 1.6), GridDim(columns: 2, rows: 1))
        XCTAssertEqual(PaneGridDimensions.calculate(count: 3, aspectRatio: 1.6), GridDim(columns: 2, rows: 2))
        XCTAssertEqual(PaneGridDimensions.calculate(count: 4, aspectRatio: 1.6), GridDim(columns: 2, rows: 2))
        XCTAssertEqual(PaneGridDimensions.calculate(count: 5, aspectRatio: 1.6), GridDim(columns: 3, rows: 2))
        XCTAssertEqual(PaneGridDimensions.calculate(count: 6, aspectRatio: 1.6), GridDim(columns: 3, rows: 2))
        let seven = PaneGridDimensions.calculate(count: 7, aspectRatio: 1.6)
        XCTAssertGreaterThanOrEqual(seven.columns * seven.rows, 7)
        let eight = PaneGridDimensions.calculate(count: 8, aspectRatio: 1.6)
        XCTAssertGreaterThanOrEqual(eight.columns * eight.rows, 8)
    }

    func testTallAndWideAspectRatios() {
        XCTAssertEqual(PaneGridDimensions.calculate(count: 2, aspectRatio: 0.8), GridDim(columns: 1, rows: 2))
        XCTAssertEqual(PaneGridDimensions.calculate(count: 3, aspectRatio: 2.5), GridDim(columns: 3, rows: 1))
        XCTAssertEqual(PaneGridDimensions.calculate(count: 5, aspectRatio: 0.8), GridDim(columns: 2, rows: 3))
    }

    func testRowCountsExpandsOddBottomRow() {
        XCTAssertEqual(PaneGridDimensions.rowCounts(total: 3, dim: GridDim(columns: 2, rows: 2)), [2, 1])
        XCTAssertEqual(PaneGridDimensions.rowCounts(total: 5, dim: GridDim(columns: 3, rows: 2)), [3, 2])
        XCTAssertEqual(PaneGridDimensions.rowCounts(total: 1, dim: GridDim(columns: 1, rows: 1)), [1])
    }
}
