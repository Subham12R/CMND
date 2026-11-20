import Foundation

/// A page of raw terminal bytes from an interactive session.
public struct TerminalPage: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    let data: String?
    public let cursor: Int?
    public let ended: Bool?

    public var isReady: Bool { status == "ready" }
    /// Decoded bytes; empty when the page carried none.
    public var bytes: Data { data.flatMap { Data(base64Encoded: $0) } ?? Data() }
}

public struct TerminalWriteResult: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let written: Int?
}

extension AdapterClient {
    /// Control plane accepts at most 8 KiB of input per write.
    public static let maxTerminalWrite = 8 * 1024

    public func terminalRead(sessionId: String, cursor: Int) async throws -> TerminalPage {
        try await request("terminal_read", params: .object([
            "session_id": .string(sessionId),
            "cursor": .number(Double(cursor)),
        ])).decode()
    }

    /// Sends input in bounded chunks; stops at the first refusal.
    public func terminalWrite(sessionId: String, data: Data) async throws -> TerminalWriteResult {
        var last = TerminalWriteResult(status: "ready", reason: nil, written: 0)
        var offset = data.startIndex
        while offset < data.endIndex {
            let end = data.index(offset, offsetBy: Self.maxTerminalWrite, limitedBy: data.endIndex) ?? data.endIndex
            last = try await request("terminal_write", params: .object([
                "session_id": .string(sessionId),
                "data": .string(data[offset..<end].base64EncodedString()),
            ])).decode()
            guard last.status == "ready" else { return last }
            offset = end
        }
        return last
    }

    public func terminalResize(sessionId: String, cols: Int, rows: Int) async throws -> TerminalWriteResult {
        try await request("terminal_resize", params: .object([
            "session_id": .string(sessionId),
            "cols": .number(Double(cols)),
            "rows": .number(Double(rows)),
        ])).decode()
    }
}
