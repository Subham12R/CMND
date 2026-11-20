import Foundation

// Typed operator actions over the stdio adapter. Every mutation needs an
// explicit operator decision upstream; these only carry it across the wire.

public struct AgentProfile: Decodable, Sendable, Equatable, Identifiable {
    public let id: String
    public let name: String
    public let executable: String
    public let readiness: String
    /// The stored executable no longer exists (e.g. the CLI was upgraded).
    public let missing: Bool?

    public var isConnected: Bool { readiness == "connected" }
}

public struct ProfilesDocument: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let profiles: [AgentProfile]?
}

public struct ProfileActionResult: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let profile: AgentProfile?
}

public struct PolicyDecisionSummary: Decodable, Sendable, Equatable {
    public let selectedBackend: String?
    public let isolationMode: String?
    public let reasons: [String]?
    public let deniedCapabilities: [String]?
    public let approvalRequired: Bool?
}

public struct SessionMutation: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let session: ManagedSession?
    public let decision: PolicyDecisionSummary?

    /// True when the only thing in the way is the trusted-host acknowledgement.
    public var needsTrustedHostAcknowledgement: Bool {
        guard status == "blocked", let decision else { return false }
        return decision.deniedCapabilities == ["trusted-host launch acknowledgement"]
    }
}

public struct ApprovalDecisionResult: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let decision: String?
}

public struct RouterModels: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let models: [String]?
    public let activeModel: String?
}

public struct LaunchRequest: Sendable, Equatable {
    public var profileId: String
    public var repository: String
    public var prompt: String
    /// Ask for the agent's JSON-lines output so it can be rendered live.
    public var stream: Bool

    public init(profileId: String, repository: String, prompt: String, stream: Bool = true) {
        self.profileId = profileId
        self.repository = repository
        self.prompt = prompt
        self.stream = stream
    }
}

public enum ApprovalVerdict: String, Sendable { case approve, deny }

extension AdapterClient {
    public func profiles() async throws -> ProfilesDocument {
        try await request("profiles").decode()
    }

    public func probeProfile(id: String) async throws -> ProfileActionResult {
        try await request("profile_probe", params: .object(["profile_id": .string(id)]), timeout: .seconds(30)).decode()
    }

    /// `operatorConfirmed` must come from an explicit UI confirmation.
    public func connectProfile(id: String, operatorConfirmed: Bool) async throws -> ProfileActionResult {
        try await request("profile_connect", params: .object([
            "profile_id": .string(id),
            "operator_confirmation": .bool(operatorConfirmed),
        ]), timeout: .seconds(30)).decode()
    }

    public func registerCustomProfile(path: String, launchArgs: [String]) async throws -> ProfileActionResult {
        try await request("profile_custom", params: .object([
            "path": .string(path),
            "launch_args": .array(launchArgs.map(JSONValue.string)),
        ]), timeout: .seconds(30)).decode()
    }

    /// `trustedHostConfirmed` must come from the operator's acknowledgement.
    public func launchSession(_ launch: LaunchRequest, trustedHostConfirmed: Bool) async throws -> SessionMutation {
        try await request("session_launch", params: .object([
            "profile_id": .string(launch.profileId),
            "repository": .string(launch.repository),
            "prompt": .string(launch.prompt),
            "trusted_host_confirmation": .bool(trustedHostConfirmed),
            "stream": .bool(launch.stream),
        ]), timeout: .seconds(30)).decode()
    }

    public func cancelSession(id: String, reason: String) async throws -> SessionMutation {
        try await request("session_cancel", params: .object([
            "session_id": .string(id),
            "reason": .string(reason),
        ])).decode()
    }

    public func decideApproval(id: String, verdict: ApprovalVerdict, reason: String) async throws -> ApprovalDecisionResult {
        try await request("approval_decide", params: .object([
            "request_id": .string(id),
            "decision": .string(verdict.rawValue),
            "reason": .string(reason),
        ])).decode()
    }

    public func routerModels() async throws -> RouterModels {
        try await request("router_models").decode()
    }
}
