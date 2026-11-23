import Foundation

/// One row of a session's step list. Mirrors the AI task-list design: a plan
/// whose header counts are derived from the rows, never passed in.
public struct SessionStep: Identifiable, Sendable, Equatable {
    public enum Status: Sendable, Equatable { case pending, running, done, failed }

    public let id: String
    public let label: String
    public let note: String?
    public let status: Status
    public let children: [SessionStep]

    public init(id: String, label: String, note: String? = nil, status: Status, children: [SessionStep] = []) {
        self.id = id
        self.label = label
        self.note = note
        self.status = status
        self.children = children
    }
}

/// Derives steps only from facts the control plane reported. A step whose
/// evidence does not exist is left out rather than shown as forever pending.
public enum SessionSteps {
    public static func derive(
        state: String,
        outputComplete: Bool,
        hasOutput: Bool,
        changedFiles: Int?,
        gitBranch: String?,
        originalChanges: Int? = nil
    ) -> [SessionStep] {
        let terminal = ["completed", "failed", "cancelled", "expired"].contains(state)
        var steps: [SessionStep] = []

        steps.append(SessionStep(
            id: "reserve",
            label: "Reserve session",
            status: state == "queued" ? .running : .done
        ))

        let run: SessionStep
        switch state {
        case "queued":
            run = SessionStep(id: "run", label: "Run agent", status: .pending)
        case "running":
            run = SessionStep(id: "run", label: "Run agent", status: .running)
        case "approval_pending":
            run = SessionStep(id: "run", label: "Run agent", status: .running, children: [
                SessionStep(id: "approval", label: "Wait for approval", note: "Approvals", status: .running),
            ])
        case "completed":
            run = SessionStep(id: "run", label: "Run agent", status: .done)
        case "failed":
            run = SessionStep(id: "run", label: "Run agent", note: "failed", status: .failed)
        case "cancelled", "expired":
            run = SessionStep(id: "run", label: "Run agent", note: state, status: .failed)
        default:
            run = SessionStep(id: "run", label: "Run agent", note: state, status: .pending)
        }
        steps.append(run)

        let capture: SessionStep.Status
        if outputComplete {
            capture = .done
        } else if hasOutput || (!terminal && state != "queued") {
            capture = .running
        } else {
            capture = .pending
        }
        steps.append(SessionStep(
            id: "output",
            label: "Capture output",
            note: outputComplete && !hasOutput ? "empty" : nil,
            status: capture
        ))

        if let gitBranch {
            steps.append(SessionStep(id: "git", label: "Record git context", note: gitBranch, status: .done))
        }
        if let changedFiles {
            steps.append(SessionStep(
                id: "changes",
                label: "Record changed files",
                note: changedFiles == 1 ? "1 file" : "\(changedFiles) files",
                status: .done
            ))
        }
        if let originalChanges {
            steps.append(SessionStep(
                id: "original",
                label: "Original repository untouched",
                note: originalChanges == 0 ? nil : (originalChanges == 1 ? "1 path changed" : "\(originalChanges) paths changed"),
                status: originalChanges == 0 ? .done : .failed
            ))
        }
        return steps
    }

    /// Done/total across rows and their children, for the header.
    public static func progress(_ steps: [SessionStep]) -> (done: Int, total: Int) {
        let all = steps.flatMap { [$0] + $0.children }
        return (all.filter { $0.status == .done }.count, all.count)
    }
}
