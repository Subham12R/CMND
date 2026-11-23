import OdessusKit
import SwiftUI

struct SheetHost: View {
    @Environment(AppModel.self) private var model
    let sheet: ActiveSheet

    var body: some View {
        switch sheet {
        case .trust:
            TrustSheet()
        case .cancelSession(let id):
            CancelSessionSheet(sessionId: id)
        case .decideApproval(let approval, let verdict):
            ApprovalDecisionSheet(approval: approval, verdict: verdict)
        case .connectProfile(let profile):
            ConnectProfileSheet(profile: profile)
        case .shortcuts:
            ShortcutsSheet()
        }
    }
}

// MARK: - Trust

struct TrustSheet: View {
    @Environment(AppModel.self) private var model
    /// Explicit, separate consent: a held or repeating key that opened this
    /// sheet must never be able to grant trust.
    @State private var understood = false
    @State private var armed = false

    var body: some View {
        SheetChrome(
            title: "Run without isolation?",
            subtitle: "Sessions launched from Odessus run the agent CLI directly on this Mac. No sandbox, container or VM is involved.",
            symbol: "exclamationmark.shield.fill",
            tint: .orange
        ) {
            VStack(alignment: .leading, spacing: 8) {
                point("person.crop.circle", "The agent runs as your user, with your files, keychain access and network.")
                point("doc.on.doc", "It starts in a working copy of the repository, but nothing stops it reaching outside it.")
                point("clock", "This acknowledgement lasts until Odessus quits. You can revoke it in Settings.")
            }
            Toggle(isOn: $understood) {
                Text("I understand this agent runs with my user's access, not in a sandbox.")
                    .font(Theme.body)
            }
            .toggleStyle(.checkbox)
            if let pending = model.pendingLaunch {
                HStack(spacing: 6) {
                    Text("Pending:").foregroundStyle(Theme.subtle)
                    Text(model.profile(pending.profileId)?.name ?? "agent").fontWeight(.medium)
                    Text("in").foregroundStyle(Theme.subtle)
                    Text(URL(fileURLWithPath: pending.repository).lastPathComponent).fontWeight(.medium)
                }
                .font(Theme.small)
            } else if let pipeline = model.pendingPipeline {
                HStack(spacing: 6) {
                    Text("Pending pipeline:").foregroundStyle(Theme.subtle)
                    Text("\(pipeline.stages.count) stages").fontWeight(.medium)
                    Text("in").foregroundStyle(Theme.subtle)
                    Text(URL(fileURLWithPath: pipeline.repository).lastPathComponent).fontWeight(.medium)
                }
                .font(Theme.small)
            }
        } footer: {
            Spacer()
            Button("Not now") {
                model.pendingLaunch = nil
                model.pendingAgent = nil
                model.pendingPipeline = nil
                model.closeSheets()
            }
            .buttonStyle(.secondaryAction)
            .keyboardShortcut(.cancelAction)
            let hasPending = model.pendingLaunch != nil || model.pendingAgent != nil || model.pendingPipeline != nil
            Button(hasPending ? "Allow and launch" : "Allow trusted host") {
                guard armed, understood else { return }
                Task { await model.acknowledgeTrustedHost(resume: hasPending) }
            }
            .buttonStyle(ActionButtonStyle(kind: .danger))
            .disabled(!(armed && understood))
            .animation(Motion.fade, value: armed && understood)
        }
        .frame(width: 480)
        .task {
            // Ignore input that was already in flight when the sheet appeared.
            try? await Task.sleep(for: .seconds(1))
            armed = true
        }
    }

    private func point(_ symbol: String, _ text: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: symbol).font(.system(size: 11)).foregroundStyle(Theme.muted).frame(width: 16)
            Text(text).font(Theme.body).fixedSize(horizontal: false, vertical: true)
        }
    }
}

// MARK: - Cancel

struct CancelSessionSheet: View {
    @Environment(AppModel.self) private var model
    let sessionId: String
    @State private var reason = "Cancelled from the Odessus app"

    var body: some View {
        SheetChrome(
            title: "Cancel session \(String(sessionId.prefix(8)))?",
            subtitle: "The agent process is stopped. Output captured so far is kept as evidence.",
            symbol: "stop.circle.fill",
            tint: .red
        ) {
            VStack(alignment: .leading, spacing: 6) {
                FieldLabel(text: "Reason (recorded)")
                TextField("Why are you stopping it?", text: $reason).themedField()
            }
        } footer: {
            Spacer()
            Button("Keep running") { model.closeSheets() }
                .buttonStyle(.secondaryAction)
                .keyboardShortcut(.cancelAction)
            Button {
                let text = reason.trimmingCharacters(in: .whitespaces)
                model.closeSheets()
                Task { await model.cancel(sessionId: sessionId, reason: text) }
            } label: { Text("Cancel session") }
                .buttonStyle(.dangerAction)
                .keyboardShortcut(.return, modifiers: .command)
                .disabled(reason.trimmingCharacters(in: .whitespaces).isEmpty)
        }
        .frame(width: 440)
    }
}

// MARK: - Approval

struct ApprovalDecisionSheet: View {
    @Environment(AppModel.self) private var model
    let approval: Approval
    let verdict: ApprovalVerdict
    @State private var reason = ""

    var body: some View {
        let approving = verdict == .approve
        SheetChrome(
            title: approving ? "Approve \(approval.capability)?" : "Deny \(approval.capability)?",
            subtitle: "\(approval.requestingAgent) asked: \(approval.justification)",
            symbol: approving ? "checkmark.shield.fill" : "xmark.shield.fill",
            tint: approving ? .green : .red
        ) {
            if !approval.scope.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    FieldLabel(text: "Scope granted")
                    Text(ScopeText.render(approval.scope))
                        .font(Theme.monoSmall).foregroundStyle(Theme.muted)
                        .textSelection(.enabled)
                        .padding(10)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .background(Theme.pill, in: RoundedRectangle(cornerRadius: 8))
                }
            }
            VStack(alignment: .leading, spacing: 6) {
                FieldLabel(text: "Reason (recorded, required)", trailing: "\(reason.count)/500")
                TextField(approving ? "Why this is safe" : "Why this is refused", text: $reason).themedField()
            }
            Text("One-use and scoped to session \(String(approval.sessionId.prefix(8))). Expires \(approval.expiresAt).")
                .font(Theme.caption).foregroundStyle(Theme.subtle)
        } footer: {
            Spacer()
            Button("Back") { model.closeSheets() }
                .buttonStyle(.secondaryAction)
                .keyboardShortcut(.cancelAction)
            Button(approving ? "Approve" : "Deny") {
                let text = reason.trimmingCharacters(in: .whitespacesAndNewlines)
                model.closeSheets()
                Task { await model.decide(approval, verdict, reason: text) }
            }
            .buttonStyle(approving ? ActionButtonStyle(kind: .primary) : ActionButtonStyle(kind: .danger))
            .keyboardShortcut(.return, modifiers: .command)
            .disabled(reason.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || reason.count > 500)
        }
        .frame(width: 480)
    }
}

enum ScopeText {
    static func render(_ scope: [String: JSONValue]) -> String {
        scope.keys.sorted().map { "\($0): \(render(scope[$0]!))" }.joined(separator: "\n")
    }

    static func render(_ value: JSONValue) -> String {
        switch value {
        case .null: "null"
        case .bool(let b): b ? "true" : "false"
        case .number(let n): n.rounded() == n ? String(Int(n)) : String(n)
        case .string(let s): s
        case .array(let items): items.map(render).joined(separator: ", ")
        case .object(let object): "{" + object.keys.sorted().map { "\($0): \(render(object[$0]!))" }.joined(separator: ", ") + "}"
        }
    }
}

// MARK: - Connect agent

struct ConnectProfileSheet: View {
    @Environment(AppModel.self) private var model
    let profile: AgentProfile

    var body: some View {
        SheetChrome(
            title: "Connect \(profile.name)?",
            subtitle: "Odessus checks it runs (its version command), then allows it to be launched as an agent. It doesn't sign you in: the CLI must already be logged in.",
            symbol: "link",
            tint: .blue
        ) {
            Text(profile.executable)
                .font(Theme.monoSmall).foregroundStyle(Theme.muted)
                .textSelection(.enabled)
                .padding(10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Theme.pill, in: RoundedRectangle(cornerRadius: 8))
            Text("Only connect executables you installed and trust.")
                .font(Theme.caption).foregroundStyle(Theme.subtle)
        } footer: {
            Spacer()
            Button("Cancel") { model.closeSheets() }
                .buttonStyle(.secondaryAction)
                .keyboardShortcut(.cancelAction)
            Button("Connect") {
                model.closeSheets()
                Task { await model.connect(profile) }
            }
            .buttonStyle(.primaryAction)
            .keyboardShortcut(.return, modifiers: .command)
        }
        .frame(width: 460)
    }
}
