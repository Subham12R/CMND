import XCTest
@testable import OdessusKit

final class OutputTests: XCTestCase {
    func testReadSessionOutputSendsCursorAndDecodesPage() async throws {
        let json = #"""
        {"status":"ready","session_id":"s1","stdout":"hello\n","stderr":"",
         "cursor":{"stdout":6,"stderr":0},"complete":false,"output_truncated":false}
        """#
        let transport = ScriptedTransport { method, id, params in
            switch method {
            case "ping": return [ok(id, #"{"protocol_version":1}"#)]
            case "read_session_output":
                guard params?["session_id"] == .string("s1"),
                      params?["cursor"]?["stdout"] == .number(2) else {
                    return [failure(id, code: "bad", message: "unexpected params")]
                }
                return [ok(id, json)]
            default: return []
            }
        }
        let client = AdapterClient(transport: transport)
        try await client.start()
        let page = try await client.readSessionOutput(sessionId: "s1", cursor: OutputCursor(stdout: 2, stderr: 0))
        XCTAssertTrue(page.isReady)
        XCTAssertEqual(page.stdout, "hello\n")
        XCTAssertEqual(page.cursor, OutputCursor(stdout: 6, stderr: 0))
        XCTAssertEqual(page.complete, false)
        await client.close()
    }

    func testBlockedOutputKeepsReason() async throws {
        let json = #"{"status":"blocked","reason":"session not found"}"#
        let client = AdapterClient(transport: adapter { _, id in [ok(id, json)] })
        try await client.start()
        let page = try await client.readSessionOutput(sessionId: "x", cursor: .start)
        XCTAssertFalse(page.isReady)
        XCTAssertEqual(page.reason, "session not found")
        XCTAssertNil(page.cursor)
        await client.close()
    }
}

final class EvidenceTests: XCTestCase {
    func testEvidenceDecodesWithNulls() async throws {
        let json = #"""
        {"status":"ready","session_id":"s1",
         "git_context":{"head_commit":"abc","head_branch":"feature","base_ref":"main","dirty":false},
         "changes":{"added":["a.swift"],"removed":[],"modified":["b.swift","c.swift"],"truncated":false}}
        """#
        let client = AdapterClient(transport: adapter { _, id in [ok(id, json)] })
        try await client.start()
        let evidence = try await client.sessionEvidence(sessionId: "s1")
        XCTAssertEqual(evidence.gitContext?.headBranch, "feature")
        XCTAssertEqual(evidence.gitContext?.dirty, false)
        XCTAssertEqual(evidence.changes?.count, 3)
        await client.close()
    }

    func testMissingEvidenceIsNil() async throws {
        let json = #"{"status":"ready","session_id":"s1","git_context":null,"changes":null}"#
        let client = AdapterClient(transport: adapter { _, id in [ok(id, json)] })
        try await client.start()
        let evidence = try await client.sessionEvidence(sessionId: "s1")
        XCTAssertTrue(evidence.isReady)
        XCTAssertNil(evidence.gitContext)
        XCTAssertNil(evidence.changes)
        await client.close()
    }
}
