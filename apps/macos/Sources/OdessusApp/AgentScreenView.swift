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
                        title: "Policy Boundary",
                        tags: [
                            Theme.displayMode(session.isolationMode),
                            session.executionMode == "trusted_host" ? "Local" : "Sandboxed",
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
        .background(Theme.surface, in: RoundedRectangle(cornerRadius: 14))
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
                            .background(Theme.pill, in: RoundedRectangle(cornerRadius: 6))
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
                                .background(Theme.pill, in: RoundedRectangle(cornerRadius: 6))
                        }
                    }
                }
                .scrollIndicators(.never)
            }
        }
        .padding(12)
        .background(Theme.surface, in: RoundedRectangle(cornerRadius: 12))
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
        .background(Theme.removed.opacity(0.08), in: RoundedRectangle(cornerRadius: 12))
    }
}

// MARK: - Dot-Grid Flow Canvas

private struct FlowNodeData: Identifiable {
    let key: String
    let symbol: String
    let title: String
    let subtitle: String
    let metric1: String
    let metric2: String
    let alertText: String?
    let ring: JiggyStatusRing.Kind
    let center: CGPoint
    var hasInputPort = true
    var hasOutputPort = true
    var hasBottomPort = false

    var id: String { key }
}

private struct FlowEdgeData: Identifiable {
    let id: String
    let from: CGPoint
    let to: CGPoint
    let status: JiggyStatusRing.Kind
    var verticalBranch = false
}

private struct AgentFlowCanvasView: View {
    @Environment(AppModel.self) private var model
    @Environment(\.colorScheme) private var colorScheme
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let session: ManagedSession
    let memory: SessionMemoryDocument?
    let evidence: SessionEvidence?
    let panes: [AgentPane]
    @Binding var selectedNode: String?

    private let nodeWidth: CGFloat = 236
    private let nodeHeight: CGFloat = 94
    private let hGap: CGFloat = 76

    var body: some View {
        let graph = buildGraph()
        ZStack(alignment: .topLeading) {
            dotGridBackground

            ScrollView([.horizontal, .vertical]) {
                VStack(alignment: .center, spacing: 20) {
                    topBranchPill

                    ZStack(alignment: .topLeading) {
                        edgesLayer(edges: graph.edges)

                        ForEach(graph.nodes) { node in
                            flowNode(node)
                                .position(node.center)
                        }
                    }
                    .frame(width: graph.size.width, height: graph.size.height)
                    .padding(.horizontal, 28)
                    .padding(.bottom, 28)
                }
                .frame(minWidth: graph.size.width + 56, maxWidth: .infinity, minHeight: 420)
            }
        }
    }

    private func buildGraph() -> (nodes: [FlowNodeData], edges: [FlowEdgeData], size: CGSize) {
        let startX: CGFloat = 32 + nodeWidth / 2
        let baseY: CGFloat = 96
        let stepX = nodeWidth + hGap

        var chain: [FlowNodeData] = []
        let modeTitle = Theme.displayMode(session.isolationMode)
        let scopeTitle = session.executionMode == "trusted_host" ? "Local" : "Sandboxed"

        chain.append(
            FlowNodeData(
                key: "policy",
                symbol: session.isIsolated ? "slider.horizontal.3" : "laptopcomputer",
                title: "Policy Gate",
                subtitle: modeTitle,
                metric1: scopeTitle,
                metric2: session.shortId,
                alertText: nil,
                ring: .completed,
                center: CGPoint(x: startX, y: baseY),
                hasInputPort: false,
                hasOutputPort: true
            )
        )

        let stages = memory?.stageHistory ?? []
        let active = memory?.activeStage
        let hasUnmatchedActive = active.map { act in !stages.contains(where: { $0.index == act.index }) } ?? false
        let failedStageIndex = memory?.errorProvenance.hasError == true ? memory?.errorProvenance.failedStage : nil

        if stages.isEmpty && !hasUnmatchedActive {
            let x = startX + stepX * CGFloat(chain.count)
            let y = baseY - 14
            let harness = model.profile(session.profileId)?.name ?? "agent"
            let isErr = memory?.errorProvenance.hasError == true
            chain.append(
                FlowNodeData(
                    key: "stage-0",
                    symbol: "terminal",
                    title: harness,
                    subtitle: "Stage 1 · Harness",
                    metric1: StateStyle(session.state).title,
                    metric2: "\(evidence?.changes?.count ?? 0) files",
                    alertText: isErr ? "Error Traced" : nil,
                    ring: .init(sessionState: session.state),
                    center: CGPoint(x: x, y: y),
                    hasBottomPort: isErr
                )
            )
        } else {
            for stage in stages {
                let col = chain.count
                let x = startX + stepX * CGFloat(col)
                let stagger: CGFloat = col.isMultiple(of: 2) ? 14 : -16
                let isErr = failedStageIndex == stage.index
                chain.append(
                    FlowNodeData(
                        key: "stage-\(stage.index)",
                        symbol: "cpu",
                        title: stage.profileName,
                        subtitle: stage.shortHarnessSessionId.map { "Stage \(stage.index + 1) · #\($0)" } ?? "Stage \(stage.index + 1)",
                        metric1: "exit \(stage.exitCode)",
                        metric2: "\(stage.modifiedPaths.count) files",
                        alertText: isErr ? "Culprit Error" : nil,
                        ring: .init(paneStatus: stage.status, exitCode: stage.exitCode),
                        center: CGPoint(x: x, y: baseY + stagger),
                        hasBottomPort: isErr
                    )
                )
            }
            if let active, hasUnmatchedActive {
                let col = chain.count
                let x = startX + stepX * CGFloat(col)
                let stagger: CGFloat = col.isMultiple(of: 2) ? 14 : -16
                chain.append(
                    FlowNodeData(
                        key: "stage-\(active.index)",
                        symbol: "cpu",
                        title: active.profileName,
                        subtitle: active.harnessSessionId.map { "Stage \(active.index + 1) · #\(String($0.prefix(8)))" } ?? "Stage \(active.index + 1)",
                        metric1: active.status,
                        metric2: "live",
                        alertText: nil,
                        ring: .running,
                        center: CGPoint(x: x, y: baseY + stagger)
                    )
                )
            }
        }

        let merkleX = startX + stepX * CGFloat(chain.count)
        let merkleRing: JiggyStatusRing.Kind = memory?.errorProvenance.hasError == true
            ? .failed
            : (session.isActive ? .running : .completed)
        chain.append(
            FlowNodeData(
                key: "merkle",
                symbol: "point.3.connected.trianglepath.dotted",
                title: "Merkle Memory",
                subtitle: (memory?.merkleRoot ?? evidence?.merkleRoot).map { String($0.prefix(12)) } ?? "Session Evidence",
                metric1: evidence?.integrity?.valid == true ? "Verified" : "Recorded",
                metric2: "\(evidence?.changes?.count ?? 0) diffs",
                alertText: nil,
                ring: merkleRing,
                center: CGPoint(x: merkleX, y: baseY),
                hasInputPort: true,
                hasOutputPort: false
            )
        )

        var edges: [FlowEdgeData] = []
        for idx in 0..<(chain.count - 1) {
            let src = chain[idx]
            let dst = chain[idx + 1]
            let from = CGPoint(x: src.center.x + nodeWidth / 2, y: src.center.y)
            let to = CGPoint(x: dst.center.x - nodeWidth / 2, y: dst.center.y)
            edges.append(
                FlowEdgeData(
                    id: "\(src.key)->\(dst.key)",
                    from: from,
                    to: to,
                    status: dst.ring,
                    verticalBranch: false
                )
            )
        }

        var nodes = chain
        var maxY = nodes.map { $0.center.y + nodeHeight / 2 }.max() ?? 200
        var maxX = (nodes.last?.center.x ?? 300) + nodeWidth / 2 + 32

        if let err = memory?.errorProvenance, err.hasError {
            let sourceNode = chain.first(where: { $0.hasBottomPort }) ?? (chain.count > 1 ? chain[1] : chain[0])
            let branchCenter = CGPoint(x: sourceNode.center.x + nodeWidth / 2 + 44, y: baseY + 142)
            let branchNode = FlowNodeData(
                key: "error",
                symbol: "exclamationmark.triangle.fill",
                title: "Error Provenance",
                subtitle: "\(err.culpritPaths.count) culprit file(s)",
                metric1: "exit \(err.exitCode)",
                metric2: err.culpritChunkHashes.first.map { String($0.prefix(8)) } ?? "traced",
                alertText: nil,
                ring: .failed,
                center: branchCenter,
                hasInputPort: true,
                hasOutputPort: false
            )
            nodes.append(branchNode)
            edges.append(
                FlowEdgeData(
                    id: "\(sourceNode.key)->error",
                    from: CGPoint(x: sourceNode.center.x, y: sourceNode.center.y + nodeHeight / 2),
                    to: CGPoint(x: branchCenter.x - nodeWidth / 2, y: branchCenter.y),
                    status: .failed,
                    verticalBranch: true
                )
            )
            maxY = max(maxY, branchCenter.y + nodeHeight / 2)
            maxX = max(maxX, branchCenter.x + nodeWidth / 2 + 32)
        }

        return (nodes, edges, CGSize(width: maxX, height: maxY + 36))
    }

    @ViewBuilder
    private func edgesLayer(edges: [FlowEdgeData]) -> some View {
        let hasActiveEdge = !reduceMotion && edges.contains { $0.status == .running }
        if hasActiveEdge {
            TimelineView(.animation(minimumInterval: 1.0 / 30.0)) { context in
                let phase = CGFloat(context.date.timeIntervalSinceReferenceDate * 24)
                    .truncatingRemainder(dividingBy: 24)
                edgesCanvas(edges: edges, dashPhase: phase)
            }
        } else {
            edgesCanvas(edges: edges, dashPhase: 0)
        }
    }

    private func edgesCanvas(edges: [FlowEdgeData], dashPhase: CGFloat) -> some View {
        Canvas { ctx, _ in
            for edge in edges {
                let path = bezierPath(for: edge)
                let color: Color = switch edge.status {
                case .running: Theme.accent
                case .failed: Theme.removed.opacity(0.65)
                case .completed: Theme.muted.opacity(0.45)
                default: Theme.border
                }

                ctx.stroke(
                    path,
                    with: .color(color),
                    style: StrokeStyle(lineWidth: 1.6, lineCap: .round, lineJoin: .round)
                )

                if edge.status == .running {
                    ctx.stroke(
                        path,
                        with: .linearGradient(
                            Gradient(colors: [Theme.sky, Theme.mint, Theme.peach, Theme.blush]),
                            startPoint: edge.from,
                            endPoint: edge.to
                        ),
                        style: StrokeStyle(lineWidth: 2, lineCap: .round, dash: [5, 7], dashPhase: -dashPhase)
                    )
                }

                // Crisp filled arrowhead flush against the target left port ring.
                let tip = CGPoint(x: edge.to.x - 4, y: edge.to.y)
                var arrow = Path()
                arrow.move(to: tip)
                arrow.addLine(to: CGPoint(x: tip.x - 7, y: tip.y - 4))
                arrow.addLine(to: CGPoint(x: tip.x - 5.2, y: tip.y))
                arrow.addLine(to: CGPoint(x: tip.x - 7, y: tip.y + 4))
                arrow.closeSubpath()
                ctx.fill(arrow, with: .color(color))
            }
        }
    }

    private func bezierPath(for edge: FlowEdgeData) -> Path {
        var path = Path()
        path.move(to: edge.from)
        if edge.verticalBranch {
            let midX = (edge.from.x + edge.to.x) * 0.5
            path.addCurve(
                to: edge.to,
                control1: CGPoint(x: edge.from.x, y: edge.to.y),
                control2: CGPoint(x: midX, y: edge.to.y)
            )
        } else {
            let dx = max(36, abs(edge.to.x - edge.from.x) * 0.48)
            path.addCurve(
                to: edge.to,
                control1: CGPoint(x: edge.from.x + dx, y: edge.from.y),
                control2: CGPoint(x: edge.to.x - dx, y: edge.to.y)
            )
        }
        return path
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
        .background(Theme.surface, in: Capsule())
        .shadow(color: .black.opacity(0.05), radius: 6, y: 2)
        .padding(.top, 18)
    }

    private func flowNode(_ node: FlowNodeData) -> some View {
        let isSelected = selectedNode == node.key
        let portColor: Color = switch node.ring {
        case .running: Theme.accent
        case .failed: Theme.removed.opacity(0.75)
        case .completed: Theme.added.opacity(0.75)
        default: Theme.muted.opacity(0.6)
        }

        return Button {
            withAnimation(Motion.snappy) { selectedNode = (isSelected ? nil : node.key) }
        } label: {
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 10) {
                    Image(systemName: node.symbol)
                        .font(.system(size: 13.5, weight: .semibold))
                        .foregroundStyle(node.ring == .failed ? Theme.removed : Theme.foreground)
                        .frame(width: 28, height: 28)
                        .background(
                            (node.ring == .failed ? Theme.removed.opacity(0.12) : Theme.surface),
                            in: RoundedRectangle(cornerRadius: 8)
                        )
                    VStack(alignment: .leading, spacing: 2) {
                        Text(node.title)
                            .font(Theme.body.weight(.semibold))
                            .foregroundStyle(Theme.foreground)
                            .lineLimit(1)
                        Text(node.subtitle)
                            .font(Theme.caption)
                            .foregroundStyle(Theme.muted)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 6)
                    JiggyStatusRing(kind: node.ring, size: 14)
                }

                Spacer(minLength: 0)

                HStack {
                    Text(node.metric1)
                        .font(Theme.monoSmall)
                        .foregroundStyle(node.ring == .failed ? Theme.removed : Theme.muted)
                    Spacer()
                    if let alertText = node.alertText {
                        Text(alertText)
                            .font(.system(size: 10, weight: .semibold))
                            .foregroundStyle(Theme.amber)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Theme.amber.opacity(0.12), in: Capsule())
                    } else {
                        Text(node.metric2)
                            .font(Theme.monoSmall)
                            .foregroundStyle(Theme.subtle)
                    }
                }
            }
            .padding(12)
            .frame(width: nodeWidth, height: nodeHeight)
            .background(Theme.background, in: RoundedRectangle(cornerRadius: 14))
            .overlay(
                RoundedRectangle(cornerRadius: 14)
                    .strokeBorder(
                        isSelected ? Theme.accent : (node.alertText != nil ? Theme.amber.opacity(0.55) : Theme.hairline),
                        lineWidth: isSelected ? 1.5 : 0.75
                    )
            )
            .shadow(color: .black.opacity(isSelected ? 0.14 : 0.06), radius: isSelected ? 12 : 8, y: 3)
            .overlay(alignment: .leading) {
                if node.hasInputPort {
                    portPin(color: portColor).offset(x: -4)
                }
            }
            .overlay(alignment: .trailing) {
                if node.hasOutputPort {
                    portPin(color: portColor).offset(x: 4)
                }
            }
            .overlay(alignment: .bottom) {
                if node.hasBottomPort {
                    portPin(color: Theme.removed.opacity(0.8)).offset(y: 4)
                }
            }
        }
        .buttonStyle(.plain)
    }

    private func portPin(color: Color) -> some View {
        Circle()
            .fill(Theme.background)
            .frame(width: 8, height: 8)
            .overlay(Circle().strokeBorder(color, lineWidth: 1.5))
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
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    if tab == .general {
                        detailRow("Node", value: nodeKey)
                        detailRow("Session", value: session.id)
                        detailRow("Environment", value: Theme.displayMode(session.isolationMode))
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
        .background(Theme.background, in: RoundedRectangle(cornerRadius: 14))
        .overlay(RoundedRectangle(cornerRadius: 14).strokeBorder(Theme.hairline, lineWidth: 0.5))
        .shadow(color: .black.opacity(0.14), radius: 18, y: 6)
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
