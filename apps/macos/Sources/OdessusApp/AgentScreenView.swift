import AppKit
import OdessusKit
import SwiftUI

/// Embedded Agent Screen: visualizes live multi-harness execution as an interactive
/// step timeline (Images 6 & 7) and a dot-grid node flow canvas (Image 9).
struct AgentScreenView: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession

    enum SubView: String, CaseIterable, Identifiable {
        case timeline = "Timeline"
        case flow = "Flow Canvas"
        var id: String { rawValue }
    }

    @State private var subView: SubView = .timeline
    @State private var selectedNode: String? = nil

    var body: some View {
        let memory = model.sessionMemories[session.id]
        let evidence = model.evidence[session.id]
        let panes = model.panes[session.id] ?? []
        let output = model.outputs[session.id]

        VStack(spacing: 0) {
            agentHeader(memory: memory, panes: panes)
            HLine()

            ZStack(alignment: .topTrailing) {
                switch subView {
                case .timeline:
                    AgentTimelineView(
                        session: session,
                        memory: memory,
                        evidence: evidence,
                        panes: panes,
                        output: output
                    )
                case .flow:
                    AgentFlowCanvasView(
                        session: session,
                        memory: memory,
                        evidence: evidence,
                        panes: panes,
                        selectedNode: $selectedNode
                    )
                }

                if subView == .flow, let nodeKey = selectedNode {
                    RunDetailsCard(
                        session: session,
                        nodeKey: nodeKey,
                        memory: memory,
                        evidence: evidence,
                        onClose: { withAnimation(Motion.snappy) { selectedNode = nil } }
                    )
                    .padding(18)
                    .transition(.move(edge: .trailing).combined(with: .opacity))
                }
            }
            .animation(Motion.snappy, value: subView)
        }
        .background(Theme.background)
        .task(id: session.id) {
            await model.loadSessionSnapshot(for: session.id)
            while !Task.isCancelled && model.selection == .agentScreen && (model.session(session.id)?.isActive ?? false) {
                try? await Task.sleep(for: .seconds(2))
                guard !Task.isCancelled else { return }
                await model.loadSessionSnapshot(for: session.id)
            }
        }
    }

    private func agentHeader(memory: SessionMemoryDocument?, panes: [AgentPane]) -> some View {
        HStack(spacing: 10) {
            JiggyStatusRing(kind: .init(sessionState: session.state), size: 15)
            VStack(alignment: .leading, spacing: 1) {
                Text(model.title(for: session))
                    .font(Theme.body.weight(.semibold))
                    .lineLimit(1)
                if let objective = memory?.objective ?? model.launchedPrompts[session.id], !objective.isEmpty {
                    Text(objective)
                        .font(Theme.caption)
                        .foregroundStyle(Theme.muted)
                        .lineLimit(1)
                }
            }
            Spacer(minLength: 8)
            Picker("Agent Screen View", selection: $subView) {
                ForEach(SubView.allCases) { item in
                    Text(item.rawValue).tag(item)
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .frame(width: 190)

            IsolationBadge(mode: session.isolationMode)

            if model.isTerminal(session.id) || !panes.isEmpty {
                Button {
                    withAnimation(Motion.snappy) {
                        model.sessionViewMode[session.id] = .terminals
                        model.selection = .session(session.id)
                    }
                } label: {
                    Label("Terminals", systemImage: "terminal")
                        .font(Theme.small.weight(.medium))
                }
                .buttonStyle(.secondaryAction)
            }
        }
        .padding(.horizontal, 16)
        .frame(height: 50)
    }
}

// MARK: - Live Step Timeline (Images 6 & 7)

private struct AgentTimelineView: View {
    @Environment(AppModel.self) private var model
    let session: ManagedSession
    let memory: SessionMemoryDocument?
    let evidence: SessionEvidence?
    let panes: [AgentPane]
    let output: SessionOutput?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                // Status summary banner card (Image 6)
                statusBannerCard

                // Vertical connected timeline
                VStack(alignment: .leading, spacing: 0) {
                    timelineStep(
                        ring: .completed,
                        title: "Workspace & Baseline Merkle Snapshot",
                        tags: baselineTags,
                        isLast: false
                    ) { EmptyView() }

                    timelineStep(
                        ring: .completed,
                        title: "Policy & Isolation Boundary",
                        tags: [
                            IsolationLabel.describe(session.isolationMode).title,
                            session.executionMode,
                        ],
                        isLast: false
                    ) { EmptyView() }

                    let stages = resolvedStages
                    ForEach(Array(stages.enumerated()), id: \.offset) { idx, stage in
                        timelineStep(
                            ring: stage.ring,
                            title: "Stage \(stage.index + 1) · \(stage.harnessName)",
                            tags: stage.tags,
                            isLast: false
                        ) {
                            stageDetailCard(stage)
                        }
                    }

                    if let events = output?.stream.events, !events.isEmpty {
                        let toolCalls = events.compactMap { event -> (String, String)? in
                            if case .tool(let name, let detail) = event { return (name, detail) }
                            return nil
                        }
                        if !toolCalls.isEmpty {
                            timelineStep(
                                ring: session.isActive ? .running : .completed,
                                title: "Agent Tool Execution",
                                tags: ["\(toolCalls.count) tool calls"],
                                isLast: false
                            ) {
                                VStack(alignment: .leading, spacing: 6) {
                                    ForEach(Array(toolCalls.suffix(6).enumerated()), id: \.offset) { _, call in
                                        BeautifulToolCallRow(name: call.0, detail: call.1)
                                    }
                                }
                            }
                        }
                    }

                    timelineStep(
                        ring: finalSealRing,
                        title: "Evidence Integrity & Cleanup",
                        tags: evidenceTags,
                        isLast: true
                    ) {
                        if let provenance = memory?.errorProvenance, provenance.hasError {
                            errorProvenanceCard(provenance)
                        }
                    }
                }
            }
            .padding(24)
            .frame(maxWidth: 780, alignment: .leading)
            .frame(maxWidth: .infinity)
        }
    }

    private var statusBannerCard: some View {
        HStack(spacing: 10) {
            JiggyStatusRing(kind: .init(sessionState: session.state), size: 16)
            Text(statusHeadline)
                .font(Theme.body.weight(.semibold))
            Spacer()
            if let root = memory?.merkleRoot ?? evidence?.merkleRoot, !root.isEmpty {
                Button {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(root, forType: .string)
                    model.notify(.info, "Copied Merkle Root", detail: String(root.prefix(16)))
                } label: {
                    HStack(spacing: 4) {
                        Image(systemName: "point.3.connected.trianglepath.dotted")
                        Text(String(root.prefix(10)))
                    }
                    .font(Theme.monoSmall)
                    .foregroundStyle(Theme.muted)
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                    .background(Theme.pill, in: Capsule())
                }
                .buttonStyle(.plain)
            }
            Text(StateStyle(session.state).title.uppercased())
                .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                .foregroundStyle(StateStyle(session.state).color)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
        .background(Theme.background, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Theme.border))
        .shadow(color: .black.opacity(0.03), radius: 4, y: 1)
    }

    private var statusHeadline: String {
        if session.isActive {
            if let active = memory?.activeStage {
                return "Executing \(active.profileName) (Stage \(active.index + 1))…"
            }
            return "Executing supervised agent…"
        }
        if memory?.errorProvenance.hasError == true || session.state == "failed" {
            return "Session completed with traced failure"
        }
        return "Execution complete · evidence verified"
    }

    private var baselineTags: [String] {
        var tags: [String] = []
        if let branch = evidence?.gitContext?.headBranch { tags.append("branch: \(branch)") }
        if let commit = evidence?.gitContext?.headCommit { tags.append(String(commit.prefix(8))) }
        tags.append(Project(repository: session.repository, sessions: []).name)
        return tags
    }

    private var evidenceTags: [String] {
        var tags: [String] = []
        if let count = evidence?.changes?.count { tags.append("\(count) changed") }
        if let integrity = evidence?.integrity {
            tags.append(integrity.valid ? "hash-chain valid" : "chain problem")
        }
        return tags
    }

    private var finalSealRing: JiggyStatusRing.Kind {
        if memory?.errorProvenance.hasError == true || session.state == "failed" { return .failed }
        if session.isActive { return .pending }
        return .completed
    }

    private struct StageItem {
        let index: Int
        let paneId: String
        let harnessName: String
        let harnessSessionId: String?
        let status: String
        let exitCode: Int?
        let rootBefore: String?
        let rootAfter: String?
        let modifiedPaths: [String]
        let ring: JiggyStatusRing.Kind

        var tags: [String] {
            var list: [String] = []
            if let shortId = harnessSessionId.map({ String($0.prefix(8)) }) {
                list.append("#\(shortId)")
            }
            if let exitCode {
                list.append("exit \(exitCode)")
            } else {
                list.append(status)
            }
            return list
        }
    }

    private var resolvedStages: [StageItem] {
        if let memory, !memory.stageHistory.isEmpty {
            var items = memory.stageHistory.map { s in
                StageItem(
                    index: s.index,
                    paneId: s.paneId ?? String(s.index),
                    harnessName: s.profileName,
                    harnessSessionId: s.harnessSessionId,
                    status: s.status,
                    exitCode: s.exitCode,
                    rootBefore: s.rootBefore,
                    rootAfter: s.rootAfter,
                    modifiedPaths: s.modifiedPaths,
                    ring: .init(paneStatus: s.status, exitCode: s.exitCode)
                )
            }
            if let active = memory.activeStage, !items.contains(where: { $0.index == active.index }) {
                items.append(
                    StageItem(
                        index: active.index,
                        paneId: active.pane ?? String(active.index),
                        harnessName: active.profileName,
                        harnessSessionId: active.harnessSessionId,
                        status: active.status,
                        exitCode: nil,
                        rootBefore: memory.merkleRoot,
                        rootAfter: nil,
                        modifiedPaths: [],
                        ring: .running
                    )
                )
            }
            return items
        }
        if !panes.isEmpty {
            return panes.map { pane in
                StageItem(
                    index: pane.stageIndex ?? (Int(pane.pane) ?? 0),
                    paneId: pane.pane,
                    harnessName: pane.name,
                    harnessSessionId: pane.harnessSessionId,
                    status: pane.status,
                    exitCode: pane.exitCode,
                    rootBefore: nil,
                    rootAfter: pane.merkleRoot,
                    modifiedPaths: [],
                    ring: .init(paneStatus: pane.status, exitCode: pane.exitCode)
                )
            }
        }
        let harnessName = model.profile(session.profileId)?.name ?? "agent"
        return [
            StageItem(
                index: 0,
                paneId: "0",
                harnessName: harnessName,
                harnessSessionId: nil,
                status: session.state,
                exitCode: session.state == "completed" ? 0 : nil,
                rootBefore: nil,
                rootAfter: evidence?.merkleRoot,
                modifiedPaths: evidence?.changes?.modified ?? [],
                ring: .init(sessionState: session.state)
            )
        ]
    }

    private func timelineStep<Detail: View>(
        ring: JiggyStatusRing.Kind,
        title: String,
        tags: [String],
        isLast: Bool,
        @ViewBuilder detail: () -> Detail
    ) -> some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(spacing: 0) {
                JiggyStatusRing(kind: ring, size: 15)
                    .padding(.top, 2)
                if !isLast {
                    Rectangle()
                        .fill(Theme.border)
                        .frame(width: 1)
                        .frame(maxHeight: .infinity)
                        .padding(.vertical, 4)
                }
            }
            .frame(width: 16)

            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 6) {
                    Text(title)
                        .font(Theme.body.weight(.medium))
                        .foregroundStyle(Theme.foreground)
                    ForEach(tags, id: \.self) { tag in
                        Text(tag)
                            .font(Theme.monoSmall)
                            .foregroundStyle(Theme.muted)
                            .padding(.horizontal, 7)
                            .padding(.vertical, 2)
                            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 5))
                            .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(Theme.border))
                    }
                    Spacer()
                }
                detail()
            }
            .padding(.bottom, isLast ? 4 : 16)
        }
    }

    private func stageDetailCard(_ stage: StageItem) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                if let before = stage.rootBefore, let after = stage.rootAfter {
                    Label("\(String(before.prefix(8))) → \(String(after.prefix(8)))", systemImage: "point.3.connected.trianglepath.dotted")
                        .font(Theme.monoSmall)
                        .foregroundStyle(Theme.muted)
                } else {
                    Label(stage.status, systemImage: "circle.dashed")
                        .font(Theme.small)
                        .foregroundStyle(Theme.muted)
                }
                Spacer()
                if let sid = stage.harnessSessionId {
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(sid, forType: .string)
                        model.notify(.info, "Copied Harness Session ID", detail: sid)
                    } label: {
                        Label("ID", systemImage: "doc.on.doc")
                            .font(Theme.caption)
                            .foregroundStyle(Theme.muted)
                    }
                    .buttonStyle(.plain)
                    .help("Copy Harness Session ID: \(sid)")
                }
                if model.isTerminal(session.id) || !panes.isEmpty {
                    Button {
                        model.openReplayPane(sessionId: session.id, pane: stage.paneId)
                        withAnimation(Motion.snappy) {
                            model.sessionViewMode[session.id] = .terminals
                            model.selection = .session(session.id)
                        }
                    } label: {
                        Label("Terminal", systemImage: "terminal")
                            .font(Theme.caption.weight(.medium))
                            .foregroundStyle(Theme.accent)
                    }
                    .buttonStyle(.plain)
                }
            }

            if !stage.modifiedPaths.isEmpty {
                ScrollView(.horizontal) {
                    HStack(spacing: 6) {
                        ForEach(stage.modifiedPaths, id: \.self) { path in
                            Text(path)
                                .font(Theme.monoSmall)
                                .foregroundStyle(Theme.foreground)
                                .padding(.horizontal, 7)
                                .padding(.vertical, 3)
                                .background(Theme.background, in: RoundedRectangle(cornerRadius: 5))
                                .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(Theme.border))
                        }
                    }
                }
                .scrollIndicators(.never)
            }
        }
        .padding(12)
        .background(Theme.surface.opacity(0.65), in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Theme.border))
    }

    private func errorProvenanceCard(_ err: ErrorProvenanceSummary) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                Image(systemName: "exclamationmark.triangle.fill")
                    .foregroundStyle(Theme.removed)
                Text("Error Provenance · Stage \((err.failedStage ?? 0) + 1) (exit \(err.exitCode))")
                    .font(Theme.small.weight(.semibold))
                    .foregroundStyle(Theme.removed)
            }
            if !err.culpritPaths.isEmpty {
                Text("Culprit files: \(err.culpritPaths.joined(separator: ", "))")
                    .font(Theme.monoSmall)
                    .textSelection(.enabled)
            }
            if !err.culpritChunkHashes.isEmpty {
                Text("Chunks: \(err.culpritChunkHashes.map { String($0.prefix(10)) }.joined(separator: ", "))")
                    .font(Theme.monoSmall)
                    .foregroundStyle(Theme.muted)
                    .textSelection(.enabled)
            }
            if !err.errorExcerpt.isEmpty {
                Text(err.errorExcerpt)
                    .font(Theme.monoSmall)
                    .foregroundStyle(Theme.muted)
                    .lineLimit(4)
                    .textSelection(.enabled)
            }
        }
        .padding(12)
        .background(Theme.removed.opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Theme.removed.opacity(0.25)))
    }
}

// MARK: - Dot-Grid Flow Canvas (Image 9)

private struct AgentFlowCanvasView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.colorScheme) private var colorScheme
    let session: ManagedSession
    let memory: SessionMemoryDocument?
    let evidence: SessionEvidence?
    let panes: [AgentPane]
    @Binding var selectedNode: String?

    var body: some View {
        ZStack(alignment: .topLeading) {
            dotGridBackground

            ScrollView([.horizontal, .vertical]) {
                VStack(alignment: .center, spacing: 28) {
                    topBranchPill

                    // Flow graph nodes connected cleanly
                    HStack(spacing: 22) {
                        flowNode(
                            key: "policy",
                            symbol: "shield.lefthalf.filled",
                            title: "Policy Gate",
                            subtitle: IsolationLabel.describe(session.isolationMode).title,
                            metric1: session.executionMode,
                            metric2: session.shortId,
                            alertText: nil,
                            ring: .completed
                        )

                        connectorArrow

                        let stages = memory?.stageHistory ?? []
                        let active = memory?.activeStage
                        let hasUnmatchedActive = active.map { act in !stages.contains(where: { $0.index == act.index }) } ?? false
                        if stages.isEmpty && !hasUnmatchedActive {
                            let harness = model.profile(session.profileId)?.name ?? "agent"
                            flowNode(
                                key: "stage-0",
                                symbol: "terminal",
                                title: harness,
                                subtitle: "Stage 1 · Harness",
                                metric1: StateStyle(session.state).title,
                                metric2: "\(evidence?.changes?.count ?? 0) files",
                                alertText: memory?.errorProvenance.hasError == true ? "Stage Error Provenance" : nil,
                                ring: .init(sessionState: session.state)
                            )
                        } else {
                            ForEach(Array(stages.enumerated()), id: \.offset) { idx, stage in
                                flowNode(
                                    key: "stage-\(stage.index)",
                                    symbol: "cpu",
                                    title: stage.profileName,
                                    subtitle: stage.shortHarnessSessionId.map { "Stage \(stage.index + 1) · #\($0)" } ?? "Stage \(stage.index + 1)",
                                    metric1: "exit \(stage.exitCode)",
                                    metric2: "\(stage.modifiedPaths.count) files",
                                    alertText: (memory?.errorProvenance.hasError == true && memory?.errorProvenance.failedStage == stage.index) ? "Culprit Error" : nil,
                                    ring: .init(paneStatus: stage.status, exitCode: stage.exitCode)
                                )
                                if idx < stages.count - 1 {
                                    connectorArrow
                                }
                            }
                            if let active, hasUnmatchedActive {
                                if !stages.isEmpty {
                                    connectorArrow
                                }
                                flowNode(
                                    key: "stage-\(active.index)",
                                    symbol: "cpu",
                                    title: active.profileName,
                                    subtitle: active.harnessSessionId.map { "Stage \(active.index + 1) · #\(String($0.prefix(8)))" } ?? "Stage \(active.index + 1)",
                                    metric1: active.status,
                                    metric2: "live",
                                    alertText: nil,
                                    ring: .running
                                )
                            }
                        }

                        connectorArrow

                        flowNode(
                            key: "merkle",
                            symbol: "point.3.connected.trianglepath.dotted",
                            title: "Merkle Memory",
                            subtitle: (memory?.merkleRoot ?? evidence?.merkleRoot).map { String($0.prefix(12)) } ?? "Session Evidence",
                            metric1: evidence?.integrity?.valid == true ? "Verified" : "Recorded",
                            metric2: "\(evidence?.changes?.count ?? 0) diffs",
                            alertText: nil,
                            ring: memory?.errorProvenance.hasError == true ? .failed : (session.isActive ? .running : .completed)
                        )
                    }
                    .padding(36)
                }
                .frame(maxWidth: .infinity, minHeight: 420)
            }
        }
    }

    private var dotGridBackground: some View {
        Canvas { ctx, size in
            let spacing: CGFloat = 18
            let dotColor = (colorScheme == .dark ? Color.white : Color.black).opacity(0.08)
            var y: CGFloat = 12
            while y < size.height {
                var x: CGFloat = 12
                while x < size.width {
                    ctx.fill(Path(ellipseIn: CGRect(x: x, y: y, width: 1.6, height: 1.6)), with: .color(dotColor))
                    x += spacing
                }
                y += spacing
            }
        }
        .background(Theme.background)
    }

    private var topBranchPill: some View {
        HStack(spacing: 10) {
            StatusDot(color: StateStyle(session.state).color, pulsing: session.isActive)
            Text(session.shortId)
                .font(Theme.monoSmall.weight(.semibold))
            if let branch = evidence?.gitContext?.headBranch {
                Label(branch, systemImage: "arrow.triangle.branch")
                    .font(Theme.monoSmall)
                    .foregroundStyle(Theme.muted)
            }
            if let commit = evidence?.gitContext?.headCommit {
                Text(String(commit.prefix(7)))
                    .font(Theme.monoSmall)
                    .foregroundStyle(Theme.subtle)
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 6)
        .background(Theme.background, in: Capsule())
        .overlay(Capsule().strokeBorder(Theme.border))
        .shadow(color: .black.opacity(0.04), radius: 4, y: 1)
        .padding(.top, 18)
    }

    private var connectorArrow: some View {
        HStack(spacing: 0) {
            Rectangle().fill(Theme.border).frame(width: 24, height: 1.5)
            Image(systemName: "chevron.right")
                .font(.system(size: 9, weight: .bold))
                .foregroundStyle(Theme.subtle)
        }
    }

    private func flowNode(
        key: String,
        symbol: String,
        title: String,
        subtitle: String,
        metric1: String,
        metric2: String,
        alertText: String?,
        ring: JiggyStatusRing.Kind
    ) -> some View {
        let isSelected = selectedNode == key
        return Button {
            withAnimation(Motion.snappy) { selectedNode = (isSelected ? nil : key) }
        } label: {
            VStack(alignment: .leading, spacing: 0) {
                if let alertText {
                    HStack(spacing: 5) {
                        Image(systemName: "exclamationmark.triangle.fill")
                            .font(.system(size: 10))
                        Text(alertText)
                            .font(Theme.caption.weight(.semibold))
                    }
                    .foregroundStyle(Theme.amber)
                    .padding(.horizontal, 10)
                    .padding(.vertical, 6)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Theme.amber.opacity(0.12))
                }
                VStack(alignment: .leading, spacing: 10) {
                    HStack(spacing: 10) {
                        Image(systemName: symbol)
                            .font(.system(size: 14, weight: .semibold))
                            .foregroundStyle(Theme.foreground)
                            .frame(width: 28, height: 28)
                            .background(Theme.surface, in: RoundedRectangle(cornerRadius: 7))
                        VStack(alignment: .leading, spacing: 2) {
                            Text(title)
                                .font(Theme.body.weight(.semibold))
                                .foregroundStyle(Theme.foreground)
                            Text(subtitle)
                                .font(Theme.caption)
                                .foregroundStyle(Theme.muted)
                                .lineLimit(1)
                        }
                        Spacer(minLength: 6)
                        JiggyStatusRing(kind: ring, size: 14)
                    }
                    HLine()
                    HStack {
                        Text(metric1)
                            .font(Theme.monoSmall)
                            .foregroundStyle(Theme.muted)
                        Spacer()
                        Text(metric2)
                            .font(Theme.monoSmall)
                            .foregroundStyle(Theme.subtle)
                    }
                }
                .padding(12)
            }
            .frame(width: 224)
            .background(Theme.background, in: RoundedRectangle(cornerRadius: 12))
            .overlay(
                RoundedRectangle(cornerRadius: 12)
                    .strokeBorder(isSelected ? Theme.accent : (alertText != nil ? Theme.amber.opacity(0.6) : Theme.border), lineWidth: isSelected ? 1.5 : 1)
            )
            .shadow(color: .black.opacity(isSelected ? 0.1 : 0.05), radius: isSelected ? 10 : 6, y: 2)
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Floating Run Details Card (Image 7)

private struct RunDetailsCard: View {
    let session: ManagedSession
    let nodeKey: String
    let memory: SessionMemoryDocument?
    let evidence: SessionEvidence?
    let onClose: () -> Void

    @State private var tab: DetailTab = .workflow

    enum DetailTab: String, CaseIterable, Identifiable {
        case general = "General"
        case workflow = "Workflow"
        var id: String { rawValue }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 8) {
                Text("Run Details")
                    .font(Theme.body.weight(.semibold))
                let ok = memory?.errorProvenance.hasError != true && session.state != "failed"
                Text(ok ? "Success" : "Error")
                    .font(Theme.caption.weight(.medium))
                    .foregroundStyle(ok ? Theme.added : Theme.removed)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2)
                    .background((ok ? Theme.added : Theme.removed).opacity(0.12), in: Capsule())
                Spacer()
                Picker("Detail Tab", selection: $tab) {
                    ForEach(DetailTab.allCases) { item in
                        Text(item.rawValue).tag(item)
                    }
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 140)
                Button(action: onClose) {
                    Image(systemName: "xmark")
                        .font(.system(size: 10, weight: .bold))
                        .foregroundStyle(Theme.subtle)
                        .frame(width: 20, height: 20)
                }
                .buttonStyle(.plain)
            }
            .padding(12)
            HLine()
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    if tab == .general {
                        detailRow("Node", value: nodeKey)
                        detailRow("Session", value: session.id)
                        detailRow("Isolation", value: IsolationLabel.describe(session.isolationMode).title)
                        if let root = memory?.merkleRoot ?? evidence?.merkleRoot {
                            detailRow("Merkle Root", value: String(root.prefix(16)))
                        }
                        if let branch = evidence?.gitContext?.headBranch {
                            detailRow("Branch", value: branch)
                        }
                    } else {
                        if let memory, !memory.stageHistory.isEmpty {
                            ForEach(memory.stageHistory) { stage in
                                HStack(spacing: 8) {
                                    JiggyStatusRing(kind: .init(paneStatus: stage.status, exitCode: stage.exitCode), size: 13)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text("Stage \(stage.index + 1) · \(stage.profileName)")
                                            .font(Theme.small.weight(.semibold))
                                        Text("\(String(stage.rootBefore.prefix(8))) → \(String(stage.rootAfter.prefix(8))) · \(stage.modifiedPaths.count) files")
                                            .font(Theme.monoSmall)
                                            .foregroundStyle(Theme.muted)
                                    }
                                    Spacer()
                                }
                                .padding(8)
                                .background(Theme.surface, in: RoundedRectangle(cornerRadius: 8))
                            }
                        } else {
                            Text("Session \(session.shortId) · State: \(StateStyle(session.state).title)")
                                .font(Theme.small)
                                .foregroundStyle(Theme.muted)
                        }
                    }
                }
                .padding(12)
            }
            .frame(maxHeight: 260)
        }
        .frame(width: 310)
        .background(Theme.background, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Theme.border))
        .shadow(color: .black.opacity(0.12), radius: 16, y: 6)
    }

    private func detailRow(_ label: String, value: String) -> some View {
        HStack {
            Text(label)
                .font(Theme.caption)
                .foregroundStyle(Theme.muted)
                .frame(width: 84, alignment: .leading)
            Text(value)
                .font(Theme.monoSmall)
                .foregroundStyle(Theme.foreground)
                .lineLimit(1)
                .truncationMode(.middle)
                .textSelection(.enabled)
            Spacer()
        }
    }
}
