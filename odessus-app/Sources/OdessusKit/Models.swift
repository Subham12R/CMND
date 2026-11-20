import Foundation

/// Typed views of adapter documents. Each decodes defensively: the control
/// plane reports `status: "unavailable"` with a reason instead of partial data.

public struct HostBackend: Decodable, Sendable, Equatable {
    public let mode: String?
    public let hostSystem: String?
    public let architecture: String?
    public let ready: Bool?
    public let issues: [String]
}

public struct Overview: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let activeSessions: Int?
    public let maxSessions: Int?
    public let pendingApprovals: Int?
    public let extensions: Int?
    public let hostBackend: HostBackend?

    public var isReady: Bool { status == "ready" }
}

public struct ManagedSession: Decodable, Sendable, Equatable, Identifiable {
    public let id: String
    public let profileId: String
    public let repository: String
    public let workspace: String
    public let executionMode: String
    public let isolationMode: String
    public let state: String
    public let processId: Int?
    public let evidenceDirectory: String
    /// ISO-8601 creation time from the control store.
    public let createdAt: String?

    public var shortId: String { String(id.prefix(8)) }
    public var createdDate: Date? {
        guard let createdAt else { return nil }
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return formatter.date(from: createdAt) ?? ISO8601DateFormatter().date(from: createdAt)
    }
    public var isIsolated: Bool { IsolationLabel.describe(isolationMode).strength != .none }
    public var isActive: Bool { ["queued", "running", "approval_pending"].contains(state) }
}

public struct SessionsDocument: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let sessions: [ManagedSession]?
}

public struct Approval: Decodable, Sendable, Equatable, Identifiable {
    public let id: String
    public let sessionId: String
    public let requestingAgent: String
    public let capability: String
    public let scope: [String: JSONValue]
    public let justification: String
    public let requestedAt: String
    public let expiresAt: String
    public let status: String
}

public struct ApprovalsDocument: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let approvals: [Approval]?
}

extension AdapterClient {
    public func overview() async throws -> Overview { try await request("overview").decode() }
    public func sessions() async throws -> SessionsDocument { try await request("sessions").decode() }
    public func approvals() async throws -> ApprovalsDocument { try await request("approvals").decode() }
}

/// Byte offsets into a session's captured stdout/stderr. Opaque to the UI:
/// it only echoes back what the adapter returned.
public struct OutputCursor: Codable, Sendable, Equatable {
    public var stdout: Int
    public var stderr: Int

    public init(stdout: Int = 0, stderr: Int = 0) {
        self.stdout = stdout
        self.stderr = stderr
    }

    public static let start = OutputCursor()
}

public struct OutputPage: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let sessionId: String?
    public let stdout: String?
    public let stderr: String?
    public let cursor: OutputCursor?
    public let complete: Bool?
    public let outputTruncated: Bool?

    public var isReady: Bool { status == "ready" }
}

extension AdapterClient {
    /// Read-only: pages captured output from `cursor` onward.
    public func readSessionOutput(sessionId: String, cursor: OutputCursor) async throws -> OutputPage {
        let params: JSONValue = .object([
            "session_id": .string(sessionId),
            "cursor": .object([
                "stdout": .number(Double(cursor.stdout)),
                "stderr": .number(Double(cursor.stderr)),
            ]),
        ])
        return try await request("read_session_output", params: params).decode()
    }
}

/// Where a session's work sits in git, as recorded at session start.
public struct GitContextSummary: Decodable, Sendable, Equatable {
    public let headCommit: String?
    public let headBranch: String?
    public let baseRef: String?
    public let baseCommit: String?
    public let mergeBase: String?
    public let dirty: Bool?
}

/// Paths the backend changed, from the session's Merkle diff. Paths only.
public struct ChangeSet: Decodable, Sendable, Equatable {
    public let added: [String]
    public let removed: [String]
    public let modified: [String]
    public let truncated: Bool?

    public var count: Int { added.count + removed.count + modified.count }
}

public struct SessionEvidence: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let gitContext: GitContextSummary?
    public let changes: ChangeSet?
    /// Paths that changed in the original repository during the run (noise excluded).
    public let sourceChanges: [String]?
    /// Hash-chain verification of events.jsonl and recorded artifacts.
    public let integrity: EvidenceIntegrity?
    /// The session ran the agent's own terminal UI (replayable transcript).
    public let terminal: Bool?

    public var isReady: Bool { status == "ready" }
}

extension AdapterClient {
    /// Read-only: the session's recorded git binding and changed paths.
    public func sessionEvidence(sessionId: String) async throws -> SessionEvidence {
        try await request("session_evidence", params: .object(["session_id": .string(sessionId)])).decode()
    }
}

public struct EvidenceIntegrity: Decodable, Sendable, Equatable {
    public let valid: Bool
    public let events: Int
    public let head: String?
    public let problems: [String]

    /// Recorded before hash chaining existed: unverifiable, not tampered.
    public var isLegacy: Bool { problems.contains { $0.hasSuffix("event is not hash-chained") } }
}
