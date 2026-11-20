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
    /// Set when an agent joined an existing session.
    public let pane: String?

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
    /// Run the agent's own terminal UI under a PTY instead of headless.
    public var interactive: Bool
    /// "trusted_host" or "docker" (headless only).
    public var isolation: String
    public var cols: Int
    public var rows: Int

    public init(profileId: String, repository: String, prompt: String,
                interactive: Bool = false, isolation: String = "trusted_host",
                cols: Int = 120, rows: Int = 32) {
        self.profileId = profileId
        self.repository = repository
        self.prompt = prompt
        self.isolation = isolation
        self.interactive = interactive && isolation == "trusted_host"
        self.stream = !self.interactive
        self.cols = cols
        self.rows = rows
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
            "interactive": .bool(launch.interactive),
            "isolation": .string(launch.isolation),
            "cols": .number(Double(launch.cols)),
            "rows": .number(Double(launch.rows)),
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

/// Where an agent can run right now; an unavailable mode explains why.
public struct IsolationOption: Decodable, Sendable, Equatable, Identifiable {
    public let mode: String
    public let available: Bool
    public let reason: String?
    public let fix: String?
    public let canStartRuntime: Bool?

    public var id: String { mode }
}

public struct IsolationOptions: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let options: [IsolationOption]?
}

public struct ContainerRuntimeInfo: Decodable, Sendable, Equatable {
    public let status: String
    public let available: Bool?
    public let kind: String?
    public let version: String?
    public let issues: [String]?
    /// An installed but stopped runtime the app can start ("OrbStack"/"Docker").
    public let startable: String?
}

extension AdapterClient {
    public func isolationOptions(profileId: String) async throws -> IsolationOptions {
        try await request("isolation_options", params: .object(["profile_id": .string(profileId)]),
                          timeout: .seconds(20)).decode()
    }

    public func containerRuntime() async throws -> ContainerRuntimeInfo {
        try await request("container_runtime", timeout: .seconds(20)).decode()
    }

    /// Opens OrbStack (or Docker Desktop). Only from an explicit operator click.
    public func startContainerRuntime() async throws -> TerminalWriteResult {
        try await request("runtime_start", timeout: .seconds(20)).decode()
    }
}
