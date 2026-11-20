import XCTest
@testable import OdessusKit

/// Records the params of the one non-ping request and answers with `result`.
private func recording(_ result: String, into box: ParamsBox, overrides: [String: String] = [:]) -> ScriptedTransport {
    ScriptedTransport { method, id, params in
        if method == "ping" { return [ok(id, #"{"protocol_version":1}"#)] }
        box.set(method, params)
        return [ok(id, overrides[method] ?? result)]
    }
}

final class ParamsBox: @unchecked Sendable {
    private let lock = NSLock()
    private var stored: (String, JSONValue?)?
    func set(_ method: String, _ params: JSONValue?) { lock.withLock { stored = (method, params) } }
    var method: String? { lock.withLock { stored?.0 } }
    var params: JSONValue? { lock.withLock { stored?.1 } }
}

final class ActionTests: XCTestCase {
    func testLaunchCarriesConfirmationAndDetectsAcknowledgementBlock() async throws {
        let box = ParamsBox()
        let blocked = #"""
        {"status":"blocked","reason":"trusted-host launch acknowledgement required",
         "decision":{"selected_tier":"blocked","selected_backend":"none","execution_mode":"isolated",
         "isolation_mode":"none","reasons":["trusted-host launch acknowledgement required"],
         "denied_capabilities":["trusted-host launch acknowledgement"],"approval_required":true}}
        """#
        let client = AdapterClient(transport: recording(blocked, into: box))
        try await client.start()
        let result = try await client.launchSession(
            LaunchRequest(profileId: "p", repository: "/r", prompt: "hi"), trustedHostConfirmed: false)
        XCTAssertEqual(box.method, "session_launch")
        XCTAssertEqual(box.params?["trusted_host_confirmation"], .bool(false))
        XCTAssertEqual(box.params?["prompt"], .string("hi"))
        XCTAssertTrue(result.needsTrustedHostAcknowledgement)
        await client.close()
    }

    func testPolicyBlockIsNotMistakenForAcknowledgement() async throws {
        let json = #"""
        {"status":"blocked","reason":"trusted-host request violates hard policy",
         "decision":{"selected_backend":"none","isolation_mode":"none","reasons":["x"],
         "denied_capabilities":["connected agent profile"],"approval_required":false}}
        """#
        let client = AdapterClient(transport: recording(json, into: ParamsBox()))
        try await client.start()
        let result = try await client.launchSession(
            LaunchRequest(profileId: "p", repository: "/r", prompt: "hi"), trustedHostConfirmed: true)
        XCTAssertFalse(result.needsTrustedHostAcknowledgement)
        XCTAssertEqual(result.decision?.deniedCapabilities, ["connected agent profile"])
        await client.close()
    }

    func testRunningLaunchReturnsSession() async throws {
        let json = #"""
        {"status":"running","session":{"id":"0b1c2d3e-aaaa-bbbb-cccc-111122223333","profile_id":"p",
         "repository":"/r","workspace":"/w","prompt_digest":"d","execution_mode":"trusted_host",
         "isolation_mode":"trusted_host","state":"running","process_id":42,"evidence_directory":"/e"},
         "decision":{"selected_backend":"trusted_host","isolation_mode":"trusted_host","reasons":["ok"]}}
        """#
        let client = AdapterClient(transport: recording(json, into: ParamsBox()))
        try await client.start()
        let result = try await client.launchSession(
            LaunchRequest(profileId: "p", repository: "/r", prompt: "hi"), trustedHostConfirmed: true)
        XCTAssertEqual(result.session?.processId, 42)
        XCTAssertEqual(result.decision?.isolationMode, "trusted_host")
        await client.close()
    }

    func testApprovalCancelAndProfileActionsSendExactParams() async throws {
        let box = ParamsBox()
        let client = AdapterClient(transport: recording(#"{"status":"ready"}"#, into: box,
                                                       overrides: ["approval_decide": #"{"status":"ready","decision":"denied"}"#]))
        try await client.start()
        let decided = try await client.decideApproval(id: "a1", verdict: .deny, reason: "no")
        XCTAssertEqual(decided.decision, "denied")
        XCTAssertEqual(box.params, .object(["request_id": .string("a1"), "decision": .string("deny"), "reason": .string("no")]))

        _ = try await client.cancelSession(id: "s1", reason: "stop")
        XCTAssertEqual(box.method, "session_cancel")
        XCTAssertEqual(box.params, .object(["session_id": .string("s1"), "reason": .string("stop")]))

        _ = try await client.connectProfile(id: "p1", operatorConfirmed: true)
        XCTAssertEqual(box.params?["operator_confirmation"], .bool(true))

        _ = try await client.registerCustomProfile(path: "/bin/agent", launchArgs: ["--x"])
        XCTAssertEqual(box.params?["launch_args"], .array([.string("--x")]))
        await client.close()
    }

    func testProfilesDecode() async throws {
        let json = #"""
        {"status":"ready","profiles":[{"id":"p1","name":"claude","executable":"/x/claude","readiness":"connected"},
         {"id":"p2","name":"codex","executable":"/x/codex","readiness":"detected"}]}
        """#
        let client = AdapterClient(transport: recording(json, into: ParamsBox()))
        try await client.start()
        let document = try await client.profiles()
        XCTAssertEqual(document.profiles?.filter(\.isConnected).map(\.name), ["claude"])
        await client.close()
    }
}

final class TerminalClientTests: XCTestCase {
    func testWritesAreChunkedAndBase64Encoded() async throws {
        let box = ChunkBox()
        let transport = ScriptedTransport { method, id, params in
            if method == "ping" { return [ok(id, #"{"protocol_version":1}"#)] }
            if method == "terminal_write", case .string(let encoded)? = params?["data"] {
                box.append(Data(base64Encoded: encoded)!.count)
                return [ok(id, #"{"status":"ready","written":1}"#)]
            }
            return [ok(id, #"{"status":"ready","data":"G1sxbWhp","cursor":6,"ended":false}"#)]
        }
        let client = AdapterClient(transport: transport)
        try await client.start()
        _ = try await client.terminalWrite(sessionId: "s", data: Data(repeating: 65, count: 20_000))
        XCTAssertEqual(box.sizes, [8192, 8192, 3616])
        let page = try await client.terminalRead(sessionId: "s", cursor: 0)
        XCTAssertEqual(page.bytes, Data([0x1b, 0x5b, 0x31, 0x6d, 0x68, 0x69]))
        XCTAssertEqual(page.cursor, 6)
        await client.close()
    }

    func testInteractiveLaunchSendsPtyFieldsAndNoStream() {
        let request = LaunchRequest(profileId: "p", repository: "/r", prompt: "", interactive: true, cols: 90, rows: 28)
        XCTAssertFalse(request.stream)
        XCTAssertTrue(request.interactive)
        XCTAssertEqual(LaunchRequest(profileId: "p", repository: "/r", prompt: "x").stream, true)
    }
}

final class ChunkBox: @unchecked Sendable {
    private let lock = NSLock()
    private var stored: [Int] = []
    func append(_ size: Int) { lock.withLock { stored.append(size) } }
    var sizes: [Int] { lock.withLock { stored } }
}

final class MultiAgentClientTests: XCTestCase {
    func testAddAgentAndPanesDecode() async throws {
        let box = ParamsBox()
        let transport = ScriptedTransport { method, id, params in
            if method == "ping" { return [ok(id, #"{"protocol_version":1}"#)] }
            box.set(method, params)
            if method == "session_add_agent" { return [ok(id, #"{"status":"running","pane":"2"}"#)] }
            return [ok(id, #"{"status":"ready","panes":[{"pane":"0","profile_id":"p","name":"claude","status":"working","exit_code":null},{"pane":"2","name":"codex","status":"done","exit_code":0}]}"#)]
        }
        let client = AdapterClient(transport: transport)
        try await client.start()
        let joined = try await client.addAgent(sessionId: "s", profileId: "p2", trustedHostConfirmed: true)
        XCTAssertEqual(joined.pane, "2")
        XCTAssertEqual(box.params?["trusted_host_confirmation"], .bool(true))
        let panes = try await client.sessionPanes(sessionId: "s")
        XCTAssertEqual(panes.panes?.map(\.name), ["claude", "codex"])
        XCTAssertEqual(panes.panes?.first?.isMain, true)
        XCTAssertEqual(panes.panes?.last?.exitCode, 0)
        await client.close()
    }
}

final class IsolationClientTests: XCTestCase {
    func testDockerLaunchIsHeadlessAndOptionsDecode() async throws {
        let request = LaunchRequest(profileId: "p", repository: "/r", prompt: "x", interactive: true, isolation: "docker")
        XCTAssertFalse(request.interactive, "isolated runs are headless")
        XCTAssertTrue(request.stream)

        let json = #"{"status":"ready","options":[{"mode":"trusted_host","available":true,"reason":null,"fix":null,"can_start_runtime":false},{"mode":"docker","available":false,"reason":"Docker isn't running","fix":"Start OrbStack","can_start_runtime":true}]}"#
        let client = AdapterClient(transport: adapter { _, id in [ok(id, json)] })
        try await client.start()
        let options = try await client.isolationOptions(profileId: "p")
        XCTAssertEqual(options.options?.last?.canStartRuntime, true)
        XCTAssertEqual(options.options?.last?.fix, "Start OrbStack")
        await client.close()
    }

    func testCreatedAtParses() async throws {
        let json = #"{"status":"ready","sessions":[{"id":"0b1c2d3e-aaaa-bbbb-cccc-111122223333","profile_id":"p","repository":"/r","workspace":"/w","execution_mode":"isolated","isolation_mode":"docker","state":"completed","process_id":null,"evidence_directory":"/e","created_at":"2026-11-20T16:49:16.305473+05:30"}]}"#
        let client = AdapterClient(transport: adapter { _, id in [ok(id, json)] })
        try await client.start()
        let document = try await client.sessions()
        let session = try XCTUnwrap(document.sessions?.first)
        XCTAssertNotNil(session.createdDate)
        XCTAssertTrue(session.isIsolated)
        await client.close()
    }
}
