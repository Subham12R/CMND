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

public struct PipelineStageSpec: Sendable, Equatable {
    public var profileId: String
    public var prompt: String
    public var interactive: Bool
    public var name: String?

    public init(profileId: String, prompt: String = "", interactive: Bool = false, name: String? = nil) {
        self.profileId = profileId
        self.prompt = prompt
        self.interactive = interactive
        self.name = name
    }

    func toJSONValue() -> JSONValue {
        var obj: [String: JSONValue] = [
            "profile_id": .string(profileId),
            "prompt": .string(prompt),
            "interactive": .bool(interactive),
        ]
        if let name, !name.isEmpty {
            obj["name"] = .string(name)
        }
        return .object(obj)
    }
}

public struct CustomPolicyNeedsRequest: Sendable, Equatable {
    public var preset: String
    public var focusProfileId: String?
    public var focusHarnessName: String?
    public var allowHosts: [String]
    public var sbxMode: String

    public init(preset: String = "auto_route", focusProfileId: String? = nil,
                focusHarnessName: String? = nil, allowHosts: [String] = [],
                sbxMode: String = "direct_mount") {
        self.preset = preset
        self.focusProfileId = focusProfileId
        self.focusHarnessName = focusHarnessName
        self.allowHosts = allowHosts
        self.sbxMode = sbxMode
    }

    func toJSONValue() -> JSONValue {
        var obj: [String: JSONValue] = [
            "preset": .string(preset),
            "allow_hosts": .array(allowHosts.map(JSONValue.string)),
        ]
        if let focusProfileId { obj["focus_profile_id"] = .string(focusProfileId) }
        if let focusHarnessName { obj["focus_harness_name"] = .string(focusHarnessName) }
        return .object(obj)
    }
}

public struct PolicyPreviewDocument: Decodable, Sendable, Equatable {
    public let status: String
    public let reason: String?
    public let workKind: String?
    public let suggestedPreset: String?
    public let suggestedHosts: [String]?
    public let recommendedProfileId: String?
    public let recommendedHarness: String?
    public let recommendedIsolation: String?
    public let rationale: String?
    public let decision: PolicyDecisionSummary?

    public var isReady: Bool { status == "ready" }
}

public struct LaunchRequest: Sendable, Equatable {
    public var profileId: String
    public var repository: String
    public var prompt: String
    /// Ask for the agent's JSON-lines output so it can be rendered live.
    public var stream: Bool
    /// Run the agent's own terminal UI under a PTY instead of headless.
    public var interactive: Bool
    /// "trusted_host", "docker", or "docker_sandbox" (isolated headless).
    public var isolation: String
    public var cols: Int
    public var rows: Int
    public var preset: String
    public var sbxMode: String
    public var customNeeds: CustomPolicyNeedsRequest?

    public init(profileId: String, repository: String, prompt: String,
                interactive: Bool = false, isolation: String = "trusted_host",
                cols: Int = 120, rows: Int = 32,
                preset: String = "auto_route", sbxMode: String = "direct_mount",
                customNeeds: CustomPolicyNeedsRequest? = nil) {
        self.profileId = profileId
        self.repository = repository
        self.prompt = prompt
        self.isolation = isolation
        self.interactive = interactive && isolation == "trusted_host"
        self.stream = !self.interactive
        self.cols = cols
        self.rows = rows
        self.preset = preset
        self.sbxMode = sbxMode
        self.customNeeds = customNeeds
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
        var params: [String: JSONValue] = [
            "profile_id": .string(launch.profileId),
            "repository": .string(launch.repository),
            "prompt": .string(launch.prompt),
            "trusted_host_confirmation": .bool(trustedHostConfirmed),
            "stream": .bool(launch.stream),
            "interactive": .bool(launch.interactive),
            "isolation": .string(launch.isolation),
            "cols": .number(Double(launch.cols)),
            "rows": .number(Double(launch.rows)),
        ]
        if launch.preset != "auto_route" {
            params["preset"] = .string(launch.preset)
        }
        if launch.isolation == "docker_sandbox" || launch.sbxMode != "direct_mount" {
            params["sbx_mode"] = .string(launch.sbxMode)
        }
        if let customNeeds = launch.customNeeds {
            params["custom_needs"] = customNeeds.toJSONValue()
        }
        return try await request("session_launch", params: .object(params), timeout: .seconds(30)).decode()
    }

    public func launchPipeline(
        repository: String,
        stages: [PipelineStageSpec],
        objective: String,
        trustedHostConfirmed: Bool,
        interactive: Bool = true,
        cols: Int = 120,
        rows: Int = 32,
        customNeeds: CustomPolicyNeedsRequest? = nil
    ) async throws -> SessionMutation {
        var params: [String: JSONValue] = [
            "repository": .string(repository),
            "stages": .array(stages.map { $0.toJSONValue() }),
            "objective": .string(objective),
            "trusted_host_confirmation": .bool(trustedHostConfirmed),
            "interactive": .bool(interactive),
            "cols": .number(Double(cols)),
            "rows": .number(Double(rows)),
        ]
        if let customNeeds {
            params["custom_needs"] = customNeeds.toJSONValue()
        }
        return try await request("session_launch_pipeline", params: .object(params), timeout: .seconds(30)).decode()
    }

    public func evaluatePolicy(
        prompt: String,
        preset: String? = nil,
        focusProfileId: String? = nil,
        focusHarnessName: String? = nil,
        allowHosts: [String]? = nil
    ) async throws -> PolicyPreviewDocument {
        var params: [String: JSONValue] = ["prompt": .string(prompt)]
        if let preset { params["preset"] = .string(preset) }
        if let focusProfileId { params["focus_profile_id"] = .string(focusProfileId) }
        if let focusHarnessName { params["focus_harness_name"] = .string(focusHarnessName) }
        if let allowHosts { params["allow_hosts"] = .array(allowHosts.map(JSONValue.string)) }
        return try await request("policy_evaluate", params: .object(params)).decode()
    }

    public func cancelSession(id: String, reason: String) async throws -> SessionMutation {
        try await request("session_cancel", params: .object([
            "session_id": .string(id),
            "reason": .string(reason),
        ])).decode()
    }

    public func deleteSession(id: String) async throws -> SessionMutation {
        try await request("session_delete", params: .object([
            "session_id": .string(id),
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
    public let fallbackMode: String?
    public let modes: [String]?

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

    /// Starts local PostgreSQL 17 (`brew services start postgresql@17`) and initializes schema.
    public func startControlStore() async throws -> TerminalWriteResult {
        try await request("store_start", timeout: .seconds(25)).decode()
    }
}
