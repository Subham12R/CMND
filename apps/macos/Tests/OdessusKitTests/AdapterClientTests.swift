import XCTest
@testable import OdessusKit

final class AdapterClientTests: XCTestCase {
    func testStartVerifiesProtocolVersion() async throws {
        let client = AdapterClient(transport: adapter())
        try await client.start()
        await client.close()
    }

    func testStartRejectsWrongProtocolVersion() async {
        let client = AdapterClient(transport: adapter(ping: #"{"protocol_version":2}"#))
        do {
            try await client.start()
            XCTFail("expected failure")
        } catch {
            XCTAssertEqual(error as? AdapterClientError, .unsupportedVersion(2))
        }
    }

    func testRequestBeforeStartFails() async {
        let client = AdapterClient(transport: adapter())
        do {
            _ = try await client.request("ping")
            XCTFail("expected failure")
        } catch {
            XCTAssertEqual(error as? AdapterClientError, .notStarted)
        }
    }

    func testRemoteErrorsKeepCodeAndMessage() async throws {
        let client = AdapterClient(transport: adapter { _, id in
            [failure(id, code: "adapter_failure", message: "control-plane request failed")]
        })
        try await client.start()
        do {
            _ = try await client.request("sessions")
            XCTFail("expected failure")
        } catch {
            XCTAssertEqual(
                error as? AdapterClientError,
                .remote(code: "adapter_failure", message: "control-plane request failed")
            )
        }
        await client.close()
    }

    func testResponsesAreMatchedByIdNotArrivalOrder() async throws {
        let transport = ScriptedTransport { method, id, _ in
            switch method {
            case "ping": [ok(id, #"{"protocol_version":1}"#)]
            case "slow":
                // Answer an unrelated id first; the real answer must still land.
                [ok("someone-else", #"{"x":1}"#), ok(id, #"{"answer":"slow"}"#)]
            default: []
            }
        }
        let client = AdapterClient(transport: transport)
        try await client.start()
        let result = try await client.request("slow")
        XCTAssertEqual(result["answer"]?.stringValue, "slow")
        await client.close()
    }

    func testSilentAdapterTimesOut() async throws {
        let client = AdapterClient(transport: adapter { _, _ in [] }, timeout: .milliseconds(80))
        try await client.start()
        do {
            _ = try await client.request("overview")
            XCTFail("expected timeout")
        } catch {
            XCTAssertEqual(error as? AdapterClientError, .timedOut(method: "overview"))
        }
        await client.close()
    }

    func testOversizedRequestIsRejectedBeforeSending() async throws {
        let transport = adapter()
        let client = AdapterClient(transport: transport)
        try await client.start()
        let huge = JSONValue.string(String(repeating: "a", count: Wire.maxRequestBytes + 1))
        do {
            _ = try await client.request("route", params: .object(["prompt": huge]))
            XCTFail("expected failure")
        } catch {
            XCTAssertEqual(error as? AdapterClientError, .requestTooLarge)
        }
        XCTAssertEqual(transport.sent.count, 1, "only the ping may have been sent")
        await client.close()
    }

    func testOversizedResponseFailsTheWaitingCaller() async throws {
        let transport = adapter { _, id in
            let padding = String(repeating: "a", count: Wire.maxResponseBytes)
            return [ok(id, #"{"pad":"\#(padding)"}"#)]
        }
        let client = AdapterClient(transport: transport)
        try await client.start()
        do {
            _ = try await client.request("overview")
            XCTFail("expected failure")
        } catch {
            XCTAssertEqual(error as? AdapterClientError, .responseTooLarge)
        }
        await client.close()
    }

    func testDisconnectFailsPendingRequests() async throws {
        let transport = adapter { _, _ in [] }
        let client = AdapterClient(transport: transport, timeout: .seconds(5))
        try await client.start()
        async let pending = client.request("overview")
        try await Task.sleep(for: .milliseconds(50))
        transport.disconnect()
        do {
            _ = try await pending
            XCTFail("expected failure")
        } catch {
            XCTAssertEqual(error as? AdapterClientError, .disconnected)
        }
    }

    func testNonProtocolOutputIsIgnored() async throws {
        let transport = adapter { _, id in ["warning: not json", ok(id, #"{"fine":true}"#)] }
        let client = AdapterClient(transport: transport)
        try await client.start()
        let result = try await client.request("overview")
        XCTAssertEqual(result["fine"], .bool(true))
        await client.close()
    }

    func testOmitsParamsWhenNilBecauseTheAdapterRejectsParamsOnReadMethods() async throws {
        let transport = adapter { _, id in [ok(id, "{}")] }
        let client = AdapterClient(transport: transport)
        try await client.start()
        _ = try await client.request("overview")
        let last = try XCTUnwrap(transport.sent.last)
        XCTAssertFalse(last.contains("params"))
        await client.close()
    }
}
