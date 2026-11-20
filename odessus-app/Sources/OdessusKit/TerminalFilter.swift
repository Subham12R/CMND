import Foundation

/// Removes terminal requests the embedded emulator would misread.
///
/// Agent CLIs (claude, codex) send `CSI > 4 ; 2 m` (xterm "modifyOtherKeys").
/// SwiftTerm 1.2.5 ignores the `>` marker and applies it as SGR 4;2, which
/// underlines and dims everything after it. The request only negotiates key
/// encoding, which the app does not support, so dropping it is correct: the
/// agent keeps the standard key encoding. Sequences split across reads are
/// held until complete. Everything else passes through byte for byte.
public struct TerminalOutputFilter: Sendable {
    private var carry: [UInt8] = []
    /// A pending escape longer than this is not one we filter; release it.
    private let maxPending = 32

    public init() {}

    public mutating func filter(_ input: [UInt8]) -> [UInt8] {
        let bytes = carry + input
        carry.removeAll(keepingCapacity: true)
        var output: [UInt8] = []
        output.reserveCapacity(bytes.count)
        var index = 0
        while index < bytes.count {
            guard bytes[index] == 0x1B else {
                output.append(bytes[index])
                index += 1
                continue
            }
            switch match(bytes, at: index) {
            case .drop(let end):
                index = end
            case .incomplete:
                carry = Array(bytes[index...])
                return output
            case .keep:
                output.append(bytes[index])
                index += 1
            }
        }
        return output
    }

    private enum Match { case drop(Int), incomplete, keep }

    /// `ESC [ > <digits and ;> m`
    private func match(_ bytes: [UInt8], at start: Int) -> Match {
        var cursor = start + 1
        guard cursor < bytes.count else { return .incomplete }
        guard bytes[cursor] == UInt8(ascii: "[") else { return .keep }
        cursor += 1
        guard cursor < bytes.count else { return .incomplete }
        guard bytes[cursor] == UInt8(ascii: ">") else { return .keep }
        cursor += 1
        while cursor < bytes.count {
            let byte = bytes[cursor]
            if (0x30...0x39).contains(byte) || byte == UInt8(ascii: ";") {
                cursor += 1
                if cursor - start > maxPending { return .keep }
                continue
            }
            return byte == UInt8(ascii: "m") ? .drop(cursor + 1) : .keep
        }
        return .incomplete
    }
}
