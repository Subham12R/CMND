import XCTest
@testable import OdessusAppleVMCore

final class ControlProtocolTests: XCTestCase {
    func testDecodesBoundedArgvRequest() throws {
        let request = try ControlRequest.decode(
            #"{"version":1,"id":"r1","op":"exec","argv":["true"],"cwd":"/workspace","timeout_ms":1000,"max_output_bytes":4096}"#
        )

        XCTAssertEqual(request.version, 1)
        XCTAssertEqual(request.id, "r1")
        XCTAssertEqual(request.argv, ["true"])
    }

    func testRejectsEmptyArgv() {
        XCTAssertThrowsError(
            try ControlRequest.decode(
                #"{"version":1,"id":"r1","op":"exec","argv":[],"cwd":"/workspace","timeout_ms":1000,"max_output_bytes":4096}"#
            )
        )
    }

    func testRejectsOversizedFrame() {
        XCTAssertThrowsError(
            try ControlRequest.decode(String(repeating: "x", count: 65_537))
        )
    }

    func testRejectsShellStringAndInvalidBounds() {
        XCTAssertThrowsError(
            try ControlRequest.decode(
                #"{"version":1,"id":"r1","op":"exec","command":"echo hi","cwd":"/workspace","timeout_ms":1000,"max_output_bytes":4096}"#
            )
        )
        XCTAssertThrowsError(
            try ControlRequest.decode(
                #"{"version":1,"id":"r1","op":"exec","argv":["true"],"cwd":"/workspace","timeout_ms":-1,"max_output_bytes":4096}"#
            )
        )
        XCTAssertThrowsError(
            try ControlRequest.decode(
                #"{"version":1,"id":"r1","op":"exec","argv":["true"],"cwd":"/workspace","timeout_ms":1000,"max_output_bytes":100001}"#
            )
        )
    }

    func testRejectsUnknownVersionAndDuplicateRequestID() throws {
        XCTAssertThrowsError(
            try ControlRequest.decode(
                #"{"version":2,"id":"r1","op":"exec","argv":["true"],"cwd":"/workspace","timeout_ms":1000,"max_output_bytes":4096}"#
            )
        )

        let tracker = RequestTracker()
        XCTAssertNoThrow(try tracker.accept("r1"))
        XCTAssertThrowsError(try tracker.accept("r1"))
    }

    func testResponseRoundTripsWithoutPromptField() throws {
        let response = ControlResponse.execution(
            id: "r1",
            status: "succeeded",
            exitCode: 0,
            stdout: "ok",
            stderr: "",
            outputTruncated: false
        )
        let line = try response.encodedLine()

        XCTAssertFalse(line.contains("prompt"))
        XCTAssertEqual(try ControlResponse.decode(line).isolationMode, "apple_virtualization")
        XCTAssertThrowsError(
            try ControlResponse.decode(
                #"{"version":1,"id":"r1","status":"succeeded","prompt":"secret"}"#
            )
        )
    }
}
