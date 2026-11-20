import XCTest
@testable import OdessusKit

final class ModelTests: XCTestCase {
    func testReadyOverviewDecodes() async throws {
        let json = #"""
        {"status":"ready","active_sessions":1,"max_sessions":4,"pending_approvals":2,"extensions":3,
         "host_backend":{"mode":"apple_virtualization","host_system":"Darwin","architecture":"arm64","ready":true,"issues":[]}}
        """#
        let client = AdapterClient(transport: adapter { _, id in [ok(id, json)] })
        try await client.start()
        let overview = try await client.overview()
        XCTAssertTrue(overview.isReady)
        XCTAssertEqual(overview.activeSessions, 1)
        XCTAssertEqual(overview.pendingApprovals, 2)
        XCTAssertEqual(overview.hostBackend?.mode, "apple_virtualization")
        XCTAssertEqual(overview.hostBackend?.ready, true)
        await client.close()
    }

    func testUnavailableOverviewKeepsTheReason() async throws {
        let json = #"{"status":"unavailable","reason":"control-store schema is unavailable"}"#
        let client = AdapterClient(transport: adapter { _, id in [ok(id, json)] })
        try await client.start()
        let overview = try await client.overview()
        XCTAssertFalse(overview.isReady)
        XCTAssertEqual(overview.reason, "control-store schema is unavailable")
        XCTAssertNil(overview.activeSessions)
        await client.close()
    }

    func testSessionsDecodeWithNullProcessId() async throws {
        let json = #"""
        {"status":"ready","sessions":[{"id":"0b1c2d3e-aaaa-bbbb-cccc-111122223333","profile_id":"p",
         "repository":"/r","workspace":"/w","prompt_digest":"d","execution_mode":"trusted_host",
         "isolation_mode":"trusted_host","state":"running","process_id":null,"evidence_directory":"/e"}]}
        """#
        let client = AdapterClient(transport: adapter { _, id in [ok(id, json)] })
        try await client.start()
        let document = try await client.sessions()
        let session = try XCTUnwrap(document.sessions?.first)
        XCTAssertEqual(session.shortId, "0b1c2d3e")
        XCTAssertNil(session.processId)
        XCTAssertTrue(session.isActive)
        await client.close()
    }

    func testApprovalsDecodeWithStructuredScope() async throws {
        let json = #"""
        {"status":"ready","approvals":[{"id":"a1","session_id":"s1","requesting_agent":"codex",
         "capability":"network","scope":{"hosts":["api.example.com:443"],"port":443},
         "justification":"fetch docs","requested_at":"2026-11-13T00:00:00+00:00",
         "expires_at":"2026-11-13T00:10:00+00:00","status":"pending"}]}
        """#
        let client = AdapterClient(transport: adapter { _, id in [ok(id, json)] })
        try await client.start()
        let document = try await client.approvals()
        let approval = try XCTUnwrap(document.approvals?.first)
        XCTAssertEqual(approval.requestingAgent, "codex")
        XCTAssertEqual(approval.scope["port"], .number(443))
        await client.close()
    }
}

final class IsolationLabelTests: XCTestCase {
    func testOnlyVirtualMachineBoundariesAreRatedStrong() {
        XCTAssertTrue(IsolationLabel.describe("docker_sandbox").isStrong)
        XCTAssertTrue(IsolationLabel.describe("apple_virtualization").isStrong)
        XCTAssertFalse(IsolationLabel.describe("docker").isStrong)
        XCTAssertFalse(IsolationLabel.describe("wasmtime").isStrong)
        XCTAssertFalse(IsolationLabel.describe("trusted_host").isStrong)
    }

    func testTrustedHostIsNeverPresentedAsIsolated() {
        let description = IsolationLabel.describe("trusted_host")
        XCTAssertEqual(description.strength, .none)
        XCTAssertTrue(description.title.lowercased().contains("not isolated"))
    }

    func testContainerIsNotMistakenForAMicroVM() {
        XCTAssertEqual(IsolationLabel.describe("docker").strength, .container)
        XCTAssertNotEqual(IsolationLabel.describe("docker").title, IsolationLabel.describe("docker_sandbox").title)
    }

    func testUnknownModesAreNeverRatedAsIsolated() {
        let description = IsolationLabel.describe("quantum_vault")
        XCTAssertFalse(description.isStrong)
        XCTAssertEqual(description.strength, .none)
    }
}
