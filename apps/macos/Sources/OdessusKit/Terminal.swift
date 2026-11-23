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

    public func terminalRead(sessionId: String, cursor: Int, pane: String = "0") async throws -> TerminalPage {
        try await request("terminal_read", params: .object([
            "session_id": .string(sessionId),
            "cursor": .number(Double(cursor)),
            "pane": .string(pane),
        ])).decode()
    }

    /// Sends input in bounded chunks; stops at the first refusal.
    public func terminalWrite(sessionId: String, data: Data, pane: String = "0") async throws -> TerminalWriteResult {
        var last = TerminalWriteResult(status: "ready", reason: nil, written: 0)
        var offset = data.startIndex
        while offset < data.endIndex {
            let end = data.index(offset, offsetBy: Self.maxTerminalWrite, limitedBy: data.endIndex) ?? data.endIndex
            last = try await request("terminal_write", params: .object([
                "session_id": .string(sessionId),
                "data": .string(data[offset..<end].base64EncodedString()),
                "pane": .string(pane),
            ])).decode()
            guard last.status == "ready" else { return last }
            offset = end
        }
        return last
    }

    public func terminalResize(sessionId: String, cols: Int, rows: Int, pane: String = "0") async throws -> TerminalWriteResult {
        try await request("terminal_resize", params: .object([
            "session_id": .string(sessionId),
            "cols": .number(Double(cols)),
            "rows": .number(Double(rows)),
            "pane": .string(pane),
        ])).decode()
    }

    // MARK: Multiple agents in one session

    public func sessionPanes(sessionId: String) async throws -> PanesDocument {
        try await request("session_panes", params: .object(["session_id": .string(sessionId)])).decode()
    }

    /// `trustedHostConfirmed` must come from the operator's acknowledgement.
    public func addAgent(sessionId: String, profileId: String, prompt: String = "",
                         cols: Int = 100, rows: Int = 30, trustedHostConfirmed: Bool) async throws -> SessionMutation {
        try await request("session_add_agent", params: .object([
            "session_id": .string(sessionId),
            "profile_id": .string(profileId),
            "prompt": .string(prompt),
            "cols": .number(Double(cols)),
            "rows": .number(Double(rows)),
            "trusted_host_confirmation": .bool(trustedHostConfirmed),
        ]), timeout: .seconds(30)).decode()
    }

    public func closeAgent(sessionId: String, pane: String) async throws -> TerminalWriteResult {
        try await request("session_close_agent", params: .object([
            "session_id": .string(sessionId),
            "pane": .string(pane),
        ])).decode()
    }

    public func closeStage(sessionId: String, pane: String) async throws -> TerminalWriteResult {
        try await request("session_stage_close", params: .object([
            "session_id": .string(sessionId),
            "pane": .string(pane),
        ])).decode()
    }
}

/// One agent in a terminal session. `status` is herdr-style:
/// working (output is moving), idle (waiting on you), done (exited).
public struct AgentPane: Decodable, Sendable, Equatable, Identifiable {
    public let pane: String
    public let profileId: String?
    public let name: String
    public let status: String
    public let exitCode: Int?
    public let harnessSessionId: String?
    public let stageIndex: Int?
    public let closed: Bool?
    public let merkleRoot: String?

    public var id: String { pane }
    public var isMain: Bool { pane == "0" }
    public var shortHarnessSessionId: String? { harnessSessionId.map { String($0.prefix(8)) } }
    public var needsPermission: Bool { status == "needs_permission" }
    public var isWorking: Bool { status == "working" }
    public var isIdle: Bool { status == "idle" || status == "needs_permission" }

    public init(pane: String, profileId: String?, name: String, status: String, exitCode: Int?,
                harnessSessionId: String? = nil, stageIndex: Int? = nil, closed: Bool? = nil,
                merkleRoot: String? = nil) {
        self.pane = pane
        self.profileId = profileId
        self.name = name
        self.status = status
        self.exitCode = exitCode
        self.harnessSessionId = harnessSessionId
        self.stageIndex = stageIndex
        self.closed = closed
        self.merkleRoot = merkleRoot
    }
}

public struct PanesDocument: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let panes: [AgentPane]?
}
