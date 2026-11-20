import XCTest
@testable import OdessusKit

final class TerminalFilterTests: XCTestCase {
    private func run(_ chunks: [String]) -> String {
        var filter = TerminalOutputFilter()
        var out: [UInt8] = []
        for chunk in chunks { out += filter.filter(Array(chunk.utf8)) }
        return String(decoding: out, as: UTF8.self)
    }

    func testModifyOtherKeysRequestIsDropped() {
        XCTAssertEqual(run(["a\u{1b}[>4;2mb"]), "ab")
    }

    func testRealStylesPassThroughUntouched() {
        let styled = "\u{1b}[1mbold\u{1b}[22m \u{1b}[38;2;255;193;7mcolor\u{1b}[39m \u{1b}[4munder\u{1b}[24m \u{1b}[>c\u{1b}[?25l"
        XCTAssertEqual(run([styled]), styled)
    }

    func testSequenceSplitAcrossReadsIsStillDropped() {
        XCTAssertEqual(run(["x\u{1b}", "[>", "4;", "2", "my"]), "xy")
    }

    func testIncompleteNonMatchingEscapeIsReleased() {
        XCTAssertEqual(run(["\u{1b}", "[31mred"]), "\u{1b}[31mred")
    }
}
