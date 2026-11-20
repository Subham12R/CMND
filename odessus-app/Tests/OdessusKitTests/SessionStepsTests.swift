import XCTest
@testable import OdessusKit

final class SessionStepsTests: XCTestCase {
    func testRunningSessionHasOneLiveStep() {
        let steps = SessionSteps.derive(state: "running", outputComplete: false, hasOutput: true, changedFiles: nil, gitBranch: nil)
        XCTAssertEqual(steps.map(\.id), ["reserve", "run", "output"])
        XCTAssertEqual(steps.map(\.status), [.done, .running, .running])
        XCTAssertEqual(SessionSteps.progress(steps).done, 1)
    }

    func testCompletedSessionWithEvidenceIsAllDone() {
        let steps = SessionSteps.derive(state: "completed", outputComplete: true, hasOutput: false, changedFiles: 3, gitBranch: "main")
        XCTAssertEqual(steps.map(\.id), ["reserve", "run", "output", "git", "changes"])
        XCTAssertTrue(steps.allSatisfy { $0.status == .done })
        XCTAssertEqual(steps.last?.note, "3 files")
        XCTAssertEqual(steps[2].note, "empty")
        XCTAssertEqual(SessionSteps.progress(steps).done, 5)
        XCTAssertEqual(SessionSteps.progress(steps).total, 5)
    }

    func testMissingEvidenceIsOmittedNotPending() {
        let steps = SessionSteps.derive(state: "completed", outputComplete: true, hasOutput: true, changedFiles: nil, gitBranch: nil)
        XCTAssertFalse(steps.contains { $0.id == "changes" || $0.id == "git" })
    }

    func testCancelledAndApprovalStates() {
        let cancelled = SessionSteps.derive(state: "cancelled", outputComplete: false, hasOutput: false, changedFiles: nil, gitBranch: nil)
        XCTAssertEqual(cancelled[1].status, .failed)
        XCTAssertEqual(cancelled[2].status, .pending)

        let waiting = SessionSteps.derive(state: "approval_pending", outputComplete: false, hasOutput: false, changedFiles: nil, gitBranch: nil)
        XCTAssertEqual(waiting[1].children.first?.status, .running)
        XCTAssertEqual(SessionSteps.progress(waiting).total, 4)
    }

    func testOriginalChangeIsAFailedStepWithCount() {
        let steps = SessionSteps.derive(state: "failed", outputComplete: true, hasOutput: true,
                                        changedFiles: 2, gitBranch: nil, originalChanges: 3)
        XCTAssertEqual(steps.last?.id, "original")
        XCTAssertEqual(steps.last?.status, .failed)
        XCTAssertEqual(steps.last?.note, "3 paths changed")
    }

    func testEvidenceDecodesSourceChanges() throws {
        let json: JSONValue = try JSONDecoder().decode(JSONValue.self, from: Data(#"{"status":"ready","git_context":null,"changes":null,"source_changes":["a.py"]}"#.utf8))
        let evidence: SessionEvidence = try json.decode()
        XCTAssertEqual(evidence.sourceChanges, ["a.py"])
    }
}
