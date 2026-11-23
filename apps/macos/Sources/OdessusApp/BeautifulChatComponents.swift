import AppKit
import OdessusKit
import SwiftUI

// MARK: - Context Chip with Hover Card Preview (BeautifulUI Image 4)

struct BeautifulContextChip: View {
    let symbol: String
    let symbolColor: Color
    let title: String
    var badges: [String] = []
    var summaryTitle: String? = nil
    var summaryBody: String? = nil
    var onRemove: (() -> Void)? = nil

    @State private var hovering = false
    @State private var showPreview = false

    private var hasPreview: Bool {
        summaryBody != nil || !badges.isEmpty
    }

    var body: some View {
        HStack(spacing: 6) {
            Image(systemName: symbol)
                .font(.system(size: 11, weight: .semibold))
                .foregroundStyle(symbolColor)
            Text(title)
                .font(Theme.small.weight(.medium))
                .foregroundStyle(Theme.foreground)
                .lineLimit(1)
            if let onRemove {
                Button(action: onRemove) {
                    Image(systemName: "xmark")
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(Theme.subtle)
                        .frame(width: 14, height: 14)
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.horizontal, 10)
        .frame(height: 28)
        .background(hovering ? Theme.pillHover : Theme.composer, in: RoundedRectangle(cornerRadius: 8))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(hovering ? Theme.foreground.opacity(0.22) : Theme.pillBorder))
        .shadow(color: .black.opacity(hovering ? 0.08 : 0.03), radius: hovering ? 6 : 2, y: 1)
        .animation(Motion.fade, value: hovering)
        .onHover { over in
            hovering = over
            if hasPreview {
                withAnimation(Motion.snappy) { showPreview = over }
            }
        }
        .popover(isPresented: $showPreview, arrowEdge: .bottom) {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 7) {
                    Image(systemName: symbol)
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(symbolColor)
                    Text(title)
                        .font(Theme.body.weight(.semibold))
                }
                if !badges.isEmpty {
                    HStack(spacing: 6) {
                        ForEach(badges, id: \.self) { badge in
                            Text(badge)
                                .font(.system(size: 10, weight: .medium, design: .monospaced))
                                .foregroundStyle(Theme.muted)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(Theme.pill, in: Capsule())
                        }
                    }
                }
                if let summaryBody, !summaryBody.isEmpty {
                    VStack(alignment: .leading, spacing: 4) {
                        if let summaryTitle {
                            Text(summaryTitle)
                                .font(Theme.caption.weight(.semibold))
                                .foregroundStyle(Theme.amber)
                        }
                        Text(summaryBody)
                            .font(Theme.small)
                            .foregroundStyle(Theme.muted)
                            .lineLimit(5)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Theme.surface, in: RoundedRectangle(cornerRadius: 8))
                    .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Theme.border))
                }
            }
            .padding(12)
            .frame(width: 280)
        }
    }
}

// MARK: - User Message Bubble (Image 5)

struct BeautifulUserBubble: View {
    let text: String

    var body: some View {
        HStack {
            Spacer(minLength: 90)
            Text(text)
                .font(.system(size: 13.5))
                .lineSpacing(3)
                .foregroundStyle(Theme.foreground)
                .textSelection(.enabled)
                .padding(.horizontal, 14)
                .padding(.vertical, 10)
                .background(Theme.surface, in: RoundedRectangle(cornerRadius: 12))
                .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Theme.border))
        }
    }
}

// MARK: - Thinking & Reasoning Disclosure

struct BeautifulThinkingCard: View {
    let text: String
    var live: Bool = false
    @State private var expanded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Button {
                withAnimation(Motion.snappy) { expanded.toggle() }
            } label: {
                HStack(spacing: 8) {
                    JiggyStatusRing(kind: live ? .running : .completed, size: 13)
                    Text(live ? "Thinking…" : "Thought process")
                        .font(Theme.small.weight(.medium))
                        .foregroundStyle(Theme.muted)
                    if !expanded {
                        Text(firstLine)
                            .font(Theme.small)
                            .foregroundStyle(Theme.subtle)
                            .lineLimit(1)
                    }
                    Spacer(minLength: 4)
                    Image(systemName: "chevron.right")
                        .font(.system(size: 9, weight: .bold))
                        .foregroundStyle(Theme.subtle)
                        .rotationEffect(.degrees(expanded ? 90 : 0))
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 6)
                .background(Theme.surface.opacity(0.65), in: RoundedRectangle(cornerRadius: 8))
                .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Theme.border.opacity(0.75)))
            }
            .buttonStyle(.plain)

            if expanded {
                Text(text.trimmingCharacters(in: .whitespacesAndNewlines))
                    .font(Theme.small)
                    .lineSpacing(3)
                    .foregroundStyle(Theme.muted)
                    .textSelection(.enabled)
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Theme.background, in: RoundedRectangle(cornerRadius: 8))
                    .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Theme.border))
                    .transition(.opacity.combined(with: .move(edge: .top)))
            }
        }
    }

    private var firstLine: String {
        text.split(whereSeparator: \.isNewline).first.map(String.init) ?? ""
    }
}

// MARK: - Structured Tool Call Row with Diff Tint (Image 5)

struct BeautifulToolCallRow: View {
    let name: String
    let detail: String
    var resultText: String? = nil
    var isError: Bool = false

    @State private var expanded = false

    var body: some View {
        let lineStats = computeLineStats()
        VStack(alignment: .leading, spacing: 0) {
            Button {
                withAnimation(Motion.snappy) { expanded.toggle() }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: toolSymbol)
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(isError ? Theme.removed : Theme.muted)
                        .frame(width: 14)
                    Text(name)
                        .font(Theme.small.weight(.semibold))
                        .foregroundStyle(Theme.foreground)
                    Text(singleLineDetail)
                        .font(Theme.monoSmall)
                        .foregroundStyle(Theme.muted)
                        .lineLimit(1)
                        .truncationMode(.middle)
                    Spacer(minLength: 6)
                    if lineStats.added > 0 || lineStats.removed > 0 {
                        DiffBadge(added: lineStats.added, removed: lineStats.removed)
                    }
                    if hasExpandableBody {
                        Image(systemName: "chevron.right")
                            .font(.system(size: 8.5, weight: .bold))
                            .foregroundStyle(Theme.subtle)
                            .rotationEffect(.degrees(expanded ? 90 : 0))
                    }
                }
                .padding(.horizontal, 10)
                .padding(.vertical, 7)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if expanded, hasExpandableBody {
                HLine()
                ScrollView(.horizontal) {
                    VStack(alignment: .leading, spacing: 1) {
                        ForEach(Array(bodyLines.enumerated()), id: \.offset) { idx, line in
                            HStack(spacing: 8) {
                                Text("\(idx + 1)")
                                    .font(.system(size: 10, design: .monospaced))
                                    .foregroundStyle(Theme.subtle)
                                    .frame(width: 24, alignment: .trailing)
                                Text(line)
                                    .font(Theme.monoSmall)
                                    .foregroundStyle(lineForeground(line))
                                    .textSelection(.enabled)
                            }
                            .padding(.horizontal, 8)
                            .padding(.vertical, 1.5)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(lineBackground(line))
                        }
                    }
                    .padding(.vertical, 6)
                }
                .scrollIndicators(.never)
                .frame(maxHeight: 220)
                .background(Theme.background)
            }
        }
        .background(Theme.surface.opacity(0.65), in: RoundedRectangle(cornerRadius: 8))
        .overlay(
            RoundedRectangle(cornerRadius: 8)
                .strokeBorder(isError ? Theme.removed.opacity(0.35) : Theme.border)
        )
    }

    private var singleLineDetail: String {
        detail.replacingOccurrences(of: "\n", with: " ")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private var bodyLines: [String] {
        let source = (resultText?.isEmpty == false ? resultText! : detail)
        return source.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
    }

    private var hasExpandableBody: Bool {
        bodyLines.count > 1 || detail.count > 72 || (resultText?.isEmpty == false)
    }

    private func computeLineStats() -> (added: Int, removed: Int) {
        var added = 0
        var removed = 0
        for line in bodyLines {
            if line.hasPrefix("+") && !line.hasPrefix("+++") { added += 1 }
            if line.hasPrefix("-") && !line.hasPrefix("---") { removed += 1 }
        }
        return (added, removed)
    }

    private func lineForeground(_ line: String) -> Color {
        if line.hasPrefix("+") && !line.hasPrefix("+++") { return Theme.added }
        if line.hasPrefix("-") && !line.hasPrefix("---") { return Theme.removed }
        return Theme.foreground
    }

    private func lineBackground(_ line: String) -> Color {
        if line.hasPrefix("+") && !line.hasPrefix("+++") { return Theme.added.opacity(0.08) }
        if line.hasPrefix("-") && !line.hasPrefix("---") { return Theme.removed.opacity(0.08) }
        return .clear
    }

    private var toolSymbol: String {
        let lower = name.lowercased()
        if lower.contains("bash") || lower.contains("shell") || lower.contains("command") { return "terminal" }
        if lower.contains("edit") || lower.contains("write") || lower.contains("patch") { return "pencil" }
        if lower.contains("read") || lower.contains("view") { return "doc.text" }
        if lower.contains("search") || lower.contains("grep") || lower.contains("glob") || lower.contains("find") { return "magnifyingglass" }
        if lower.contains("web") || lower.contains("fetch") { return "globe" }
        return "wrench.and.screwdriver"
    }
}

// MARK: - StreamChatAI-Style Streaming Markdown + Code Cards

struct BeautifulStreamingMarkdown: View {
    let text: String
    var live: Bool = false

    private enum Segment: Identifiable {
        case prose(id: Int, content: String)
        case code(id: Int, language: String, content: String)

        var id: Int {
            switch self {
            case .prose(let id, _), .code(let id, _, _): id
            }
        }
    }

    var body: some View {
        let segments = parseSegments()
        VStack(alignment: .leading, spacing: 10) {
            ForEach(segments) { segment in
                switch segment {
                case .prose(_, let content):
                    let isLast = segment.id == segments.last?.id
                    if live && isLast {
                        TimelineView(.periodic(from: .now, by: 0.5)) { ctx in
                            let on = Int(ctx.date.timeIntervalSinceReferenceDate / 0.5) % 2 == 0
                            proseView(content, caret: on ? " ▍" : " ")
                        }
                    } else {
                        proseView(content, caret: "")
                    }
                case .code(_, let language, let code):
                    BeautifulCodeBlock(language: language, code: code)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func proseView(_ content: String, caret: String) -> some View {
        let attributed = (try? AttributedString(
            markdown: content,
            options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace)
        )) ?? AttributedString(content)
        return (Text(attributed) + Text(caret).foregroundColor(Theme.accent))
            .font(.system(size: 13.5))
            .lineSpacing(4)
            .textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func parseSegments() -> [Segment] {
        var result: [Segment] = []
        let lines = text.split(separator: "\n", omittingEmptySubsequences: false).map(String.init)
        var inCode = false
        var codeLang = ""
        var buffer: [String] = []
        var nextId = 0

        func flushProse() {
            let joined = buffer.joined(separator: "\n").trimmingCharacters(in: .whitespacesAndNewlines)
            buffer.removeAll()
            if !joined.isEmpty {
                result.append(.prose(id: nextId, content: joined))
                nextId += 1
            }
        }

        func flushCode() {
            let joined = buffer.joined(separator: "\n")
            buffer.removeAll()
            result.append(.code(id: nextId, language: codeLang, content: joined))
            nextId += 1
        }

        for line in lines {
            if line.trimmingCharacters(in: .whitespaces).hasPrefix("```") {
                if inCode {
                    flushCode()
                    inCode = false
                    codeLang = ""
                } else {
                    flushProse()
                    inCode = true
                    codeLang = String(line.trimmingCharacters(in: .whitespaces).dropFirst(3))
                }
            } else {
                buffer.append(line)
            }
        }
        if inCode {
            flushCode()
        } else {
            flushProse()
        }
        if result.isEmpty && !text.isEmpty {
            result.append(.prose(id: 0, content: text))
        }
        return result
    }
}

struct BeautifulCodeBlock: View {
    let language: String
    let code: String
    @State private var copied = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text(language.isEmpty ? "code" : language)
                    .font(.system(size: 10.5, weight: .semibold, design: .monospaced))
                    .foregroundStyle(Theme.muted)
                Spacer()
                Button {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(code, forType: .string)
                    copied = true
                    Task {
                        try? await Task.sleep(for: .seconds(1.5))
                        copied = false
                    }
                } label: {
                    HStack(spacing: 4) {
                        JiggyIcon(symbol: copied ? "checkmark" : "doc.on.doc", size: 10.5, effect: .replace, tint: copied ? Theme.added : Theme.muted)
                        Text(copied ? "Copied" : "Copy")
                            .font(Theme.caption)
                            .foregroundStyle(copied ? Theme.added : Theme.muted)
                    }
                }
                .buttonStyle(.plain)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 6)
            .background(Theme.surface)
            HLine()
            ScrollView(.horizontal) {
                Text(code)
                    .font(Theme.monoSmall)
                    .lineSpacing(3)
                    .foregroundStyle(Theme.foreground)
                    .textSelection(.enabled)
                    .padding(12)
            }
            .scrollIndicators(.never)
            .background(Theme.background)
        }
        .clipShape(RoundedRectangle(cornerRadius: 10))
        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Theme.border))
    }
}

// MARK: - Approval Card (BeautifulUI + AIToolApprovalCard)

struct BeautifulApprovalCard: View {
    @Environment(AppModel.self) private var model
    let approval: Approval

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                JiggyStatusRing(kind: .blocked, size: 15)
                Text(approval.requestingAgent)
                    .font(Theme.body.weight(.semibold))
                Text(approval.capability)
                    .font(Theme.monoSmall)
                    .foregroundStyle(Theme.amber)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 2)
                    .background(Theme.amber.opacity(0.12), in: Capsule())
                Spacer()
                Text("expires \(approval.expiresAt)")
                    .font(Theme.caption)
                    .foregroundStyle(Theme.subtle)
            }
            Text(approval.justification)
                .font(Theme.body)
                .textSelection(.enabled)
            if !approval.scope.isEmpty {
                Text(scopeText)
                    .font(Theme.monoSmall)
                    .foregroundStyle(Theme.muted)
                    .textSelection(.enabled)
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Theme.surface, in: RoundedRectangle(cornerRadius: 8))
                    .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Theme.border))
            }
            HStack(spacing: 8) {
                Button { model.selection = .session(approval.sessionId) } label: {
                    Label("Session \(String(approval.sessionId.prefix(8)))", systemImage: "arrow.up.right")
                        .font(Theme.caption.weight(.medium))
                        .foregroundStyle(Theme.muted)
                }
                .buttonStyle(.plain)
                Spacer()
                if model.inFlight.contains("approval-\(approval.id)") {
                    ProgressView().controlSize(.small)
                } else {
                    Button("Deny") { model.sheet = .decideApproval(approval, .deny) }
                        .buttonStyle(.secondaryAction)
                    Button("Approve…") { model.sheet = .decideApproval(approval, .approve) }
                        .buttonStyle(.primaryAction)
                }
            }
        }
        .padding(14)
        .background(Theme.background, in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Theme.border))
        .shadow(color: .black.opacity(0.04), radius: 6, y: 2)
    }

    private var scopeText: String {
        approval.scope.keys.sorted().map { key in "\(key): \(render(approval.scope[key]!))" }.joined(separator: "\n")
    }

    private func render(_ value: JSONValue) -> String {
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

// MARK: - Suggestion Chips on Welcome Screen (StreamChatAI SuggestionsView)

struct BeautifulSuggestionsStrip: View {
    struct Suggestion: Identifiable {
        let id = UUID()
        let symbol: String
        let title: String
        let subtitle: String
        let prompt: String
    }

    let suggestions: [Suggestion] = [
        Suggestion(
            symbol: "doc.text.magnifyingglass",
            title: "Audit repo & summarize",
            subtitle: "Inspect architecture & key entrypoints",
            prompt: "Audit this repository's structure and summarize key modules and tests."
        ),
        Suggestion(
            symbol: "checklist",
            title: "Run tests & trace errors",
            subtitle: "Pin failures to Merkle chunks",
            prompt: "Run the unit test suite, diagnose any failing tests, and fix root causes."
        ),
        Suggestion(
            symbol: "arrow.triangle.branch",
            title: "Verify & document changes",
            subtitle: "Check git diff and propose fixes",
            prompt: "Review recent uncommitted changes for correctness, edge cases, and missing test coverage."
        ),
    ]

    let onSelect: (String) -> Void

    var body: some View {
        HStack(spacing: 10) {
            ForEach(suggestions) { item in
                SuggestionButton(item: item) { onSelect(item.prompt) }
            }
        }
    }

    private struct SuggestionButton: View {
        let item: Suggestion
        let action: () -> Void
        @State private var hovering = false

        var body: some View {
            Button(action: action) {
                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 6) {
                        JiggyIcon(symbol: item.symbol, size: 11.5, effect: .wiggle, tint: Theme.accent)
                        Text(item.title)
                            .font(Theme.small.weight(.semibold))
                            .foregroundStyle(Theme.foreground)
                            .lineLimit(1)
                    }
                    Text(item.subtitle)
                        .font(Theme.caption)
                        .foregroundStyle(Theme.muted)
                        .lineLimit(1)
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(hovering ? Theme.surface : Theme.background, in: RoundedRectangle(cornerRadius: 10))
                .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(hovering ? Theme.foreground.opacity(0.2) : Theme.border))
                .shadow(color: .black.opacity(hovering ? 0.05 : 0.02), radius: hovering ? 6 : 2, y: 1)
            }
            .buttonStyle(.plain)
            .onHover { over in withAnimation(Motion.fade) { hovering = over } }
        }
    }
}
