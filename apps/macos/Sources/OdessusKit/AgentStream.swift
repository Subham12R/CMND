import Foundation

/// One readable item from an agent's live output.
public enum StreamEvent: Equatable, Sendable {
    case text(String)
    case thinking(String)
    case tool(name: String, detail: String)
    case toolResult(String, isError: Bool)
    case status(String)
    case error(String)
    case raw(String)
}

/// Incremental parser for agent CLIs' JSON-lines output (claude/agy
/// stream-json, codex --json, gemini stream-json, opencode --format json,
/// pi --mode json). Lines that are not JSON are kept verbatim as `.raw`, and
/// unrecognised JSON events are counted rather than invented into text, so the
/// view never claims more than the agent said. Partial lines wait for their
/// newline.
public struct AgentStreamParser: Sendable, Equatable {
    public private(set) var events: [StreamEvent] = []
    public private(set) var unrecognized = 0
    private var pending = ""
    private var sawPartialText = false
    private var shownText = false

    public init() {}

    public mutating func feed(_ chunk: String) {
        pending += chunk
        while let newline = pending.firstIndex(of: "\n") {
            let line = String(pending[..<newline])
            pending = String(pending[pending.index(after: newline)...])
            consume(line)
        }
    }

    /// Call when the stream is complete to flush a trailing unterminated line.
    public mutating func finish() {
        if !pending.isEmpty {
            consume(pending)
            pending = ""
        }
    }

    // MARK: - Lines

    private mutating func consume(_ line: String) {
        let trimmed = line.trimmingCharacters(in: .whitespaces)
        guard !trimmed.isEmpty else { return }
        guard trimmed.first == "{",
              let data = trimmed.data(using: .utf8),
              let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else {
            append(.raw(line + "\n"))
            return
        }
        if !parse(object) { unrecognized += 1 }
    }

    // swiftlint:disable:next cyclomatic_complexity function_body_length
    private mutating func parse(_ o: [String: Any]) -> Bool {
        let type = o["type"] as? String ?? ""
        switch type {
        // Claude / agy stream-json
        case "stream_event":
            guard let event = o["event"] as? [String: Any] else { return false }
            if event["type"] as? String == "content_block_delta", let delta = event["delta"] as? [String: Any] {
                if let text = delta["text"] as? String {
                    sawPartialText = true
                    append(.text(text))
                } else if let thinking = delta["thinking"] as? String {
                    sawPartialText = true
                    append(.thinking(thinking))
                }
            } else if event["type"] as? String == "message_stop" {
                breakMerge()
            }
            return true
        case "assistant":
            guard let message = o["message"] as? [String: Any],
                  let content = message["content"] as? [[String: Any]] else { return false }
            for block in content {
                switch block["type"] as? String {
                case "text":
                    if !sawPartialText, let text = block["text"] as? String { append(.text(text)) }
                case "thinking":
                    if !sawPartialText, let text = block["thinking"] as? String { append(.thinking(text)) }
                case "tool_use":
                    append(.tool(name: block["name"] as? String ?? "tool", detail: Self.summarize(block["input"])))
                default:
                    break
                }
            }
            sawPartialText = false
            breakMerge()
            return true
        case "user":
            guard let message = o["message"] as? [String: Any],
                  let content = message["content"] as? [[String: Any]] else { return false }
            for block in content where block["type"] as? String == "tool_result" {
                append(.toolResult(Self.text(of: block["content"]), isError: block["is_error"] as? Bool ?? false))
            }
            return true
        case "system":
            if o["subtype"] as? String == "init" {
                append(.status(["Started", o["model"] as? String].compactMap { $0 }.joined(separator: " · ")))
            }
            return true
        case "result":
            if let isError = o["is_error"] as? Bool, isError {
                let message = o["result"] as? String ?? "The agent reported an error."
                // The CLI often echoes the same failure as assistant text first.
                if case .text(let shown)? = events.last,
                   shown.trimmingCharacters(in: .whitespacesAndNewlines) == message {
                    events.removeLast()
                }
                append(.error(message))
            } else {
                if !shownText, let text = o["result"] as? String, !text.isEmpty { append(.text(text)) }
                var parts = ["Finished"]
                if let ms = o["duration_ms"] as? Double { parts.append(String(format: "%.1fs", ms / 1000)) }
                if let cost = o["total_cost_usd"] as? Double { parts.append(String(format: "$%.4f", cost)) }
                if let stats = o["stats"] as? [String: Any], let tokens = stats["total_tokens"] as? Int {
                    parts.append("\(tokens) tokens")
                }
                append(.status(parts.joined(separator: " · ")))
            }
            return true

        // Codex --json
        case "thread.started":
            append(.status("Started"))
            return true
        case "turn.started", "item.updated":
            return true
        case "item.started", "item.completed":
            guard let item = o["item"] as? [String: Any] else { return false }
            return codexItem(item, completed: type == "item.completed")
        case "turn.completed":
            if let usage = o["usage"] as? [String: Any],
               let input = usage["input_tokens"] as? Int, let output = usage["output_tokens"] as? Int {
                append(.status("Finished · \(input) in / \(output) out tokens"))
            } else {
                append(.status("Finished"))
            }
            return true
        case "turn.failed":
            let error = (o["error"] as? [String: Any])?["message"] as? String
            append(.error(error ?? "The turn failed."))
            return true
        case "error":
            let message = o["message"] as? String
                ?? (o["error"] as? [String: Any]).flatMap { $0["message"] as? String ?? ($0["data"] as? [String: Any])?["message"] as? String }
            append(.error(message ?? "The agent reported an error."))
            return true

        // Gemini stream-json
        case "init":
            append(.status(["Started", o["model"] as? String].compactMap { $0 }.joined(separator: " · ")))
            return true
        case "message":
            guard o["role"] as? String == "assistant", let content = o["content"] as? String else { return true }
            append(.text(content))
            if o["delta"] as? Bool != true { breakMerge() }
            return true
        case "tool_use":
            if let part = o["part"] as? [String: Any] { return opencodeTool(part) }
            append(.tool(name: o["tool_name"] as? String ?? "tool", detail: Self.summarize(o["parameters"])))
            return true
        case "tool_result":
            let output = Self.text(of: o["output"] ?? (o["error"] as? [String: Any])?["message"])
            append(.toolResult(output, isError: o["status"] as? String == "error"))
            return true

        // opencode --format json
        case "text":
            guard let part = o["part"] as? [String: Any], let text = part["text"] as? String else { return false }
            append(.text(text))
            breakMerge()
            return true
        case "step_start", "step_finish":
            return true

        // pi --mode json
        case "agent_start":
            append(.status("Started"))
            return true
        case "agent_end":
            append(.status("Finished"))
            return true
        case "message_update":
            guard let event = o["assistantMessageEvent"] as? [String: Any] else { return true }
            switch event["type"] as? String {
            case "text_delta": if let delta = event["delta"] as? String { append(.text(delta)) }
            case "thinking_delta": if let delta = event["delta"] as? String { append(.thinking(delta)) }
            default: break
            }
            return true
        case "message_end", "message_start", "turn_start", "turn_end":
            breakMerge()
            return true
        case "tool_execution_start":
            append(.tool(name: o["toolName"] as? String ?? "tool", detail: Self.summarize(o["args"])))
            return true
        case "tool_execution_end":
            append(.toolResult(Self.text(of: o["result"]), isError: o["isError"] as? Bool ?? false))
            return true
        default:
            return false
        }
    }

    private mutating func codexItem(_ item: [String: Any], completed: Bool) -> Bool {
        switch item["type"] as? String {
        case "agent_message":
            if completed, let text = item["text"] as? String { append(.text(text)); breakMerge() }
        case "reasoning":
            if completed, let text = item["text"] as? String { append(.thinking(text)); breakMerge() }
        case "command_execution":
            if completed {
                let exit = item["exit_code"] as? Int
                append(.toolResult(item["aggregated_output"] as? String ?? "", isError: (exit ?? 0) != 0))
            } else {
                append(.tool(name: "Shell", detail: item["command"] as? String ?? ""))
            }
        case "file_change":
            if completed {
                let paths = (item["changes"] as? [[String: Any]] ?? []).compactMap { $0["path"] as? String }
                append(.tool(name: "Edit", detail: paths.joined(separator: ", ")))
            }
        case "mcp_tool_call":
            if !completed {
                let name = [item["server"] as? String, item["tool"] as? String].compactMap { $0 }.joined(separator: ".")
                append(.tool(name: name.isEmpty ? "MCP" : name, detail: Self.summarize(item["arguments"])))
            }
        case "web_search":
            if !completed { append(.tool(name: "Search", detail: item["query"] as? String ?? "")) }
        case "error":
            append(.error(item["message"] as? String ?? "Error"))
        default:
            return completed ? false : true
        }
        return true
    }

    private mutating func opencodeTool(_ part: [String: Any]) -> Bool {
        let name = part["tool"] as? String ?? "tool"
        let state = part["state"] as? [String: Any] ?? [:]
        append(.tool(name: name, detail: Self.summarize(state["input"])))
        if let output = state["output"] {
            append(.toolResult(Self.text(of: output), isError: state["status"] as? String == "error"))
        }
        return true
    }

    // MARK: - Building

    private var mergeOpen = true

    private mutating func breakMerge() { mergeOpen = false }

    /// Adjacent text/thinking/raw deltas merge into one block until a boundary.
    private mutating func append(_ event: StreamEvent) {
        if case .text = event { shownText = true }
        if mergeOpen, let last = events.last {
            switch (last, event) {
            case (.text(let a), .text(let b)): events[events.count - 1] = .text(a + b); return
            case (.thinking(let a), .thinking(let b)): events[events.count - 1] = .thinking(a + b); return
            case (.raw(let a), .raw(let b)): events[events.count - 1] = .raw(a + b); return
            default: break
            }
        }
        events.append(event)
        mergeOpen = true
    }

    static func summarize(_ value: Any?) -> String {
        guard let value else { return "" }
        if let string = value as? String { return clip(string) }
        if let object = value as? [String: Any] {
            for key in ["command", "file_path", "path", "pattern", "query", "url", "description", "prompt"] {
                if let string = object[key] as? String { return clip(string) }
                if let array = object[key] as? [String] { return clip(array.joined(separator: " ")) }
            }
        }
        guard JSONSerialization.isValidJSONObject(value),
              let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]) else { return "" }
        return clip(String(decoding: data, as: UTF8.self))
    }

    static func text(of value: Any?) -> String {
        switch value {
        case let string as String: return string
        case let blocks as [[String: Any]]:
            return blocks.compactMap { $0["text"] as? String }.joined(separator: "\n")
        case let object as [String: Any]:
            return object["output"] as? String ?? object["text"] as? String ?? summarize(object)
        case nil: return ""
        default: return String(describing: value!)
        }
    }

    private static func clip(_ string: String, limit: Int = 200) -> String {
        let single = string.replacingOccurrences(of: "\n", with: " ")
        return single.count > limit ? String(single.prefix(limit)) + "…" : single
    }
}

/// Strips terminal ANSI/VT control and hyperlink sequences from PTY output so
/// Chat transcripts remain legible without escape noise.
public enum ANSIScrubber {
    private static let patterns: [String] = [
        "\u{1b}\\][^\u{07}\u{1b}]*(?:\u{07}|\u{1b}\\\\)", // OSC sequences (incl. OSC 8 hyperlinks)
        "\u{1b}_[^\u{07}\u{1b}]*(?:\u{07}|\u{1b}\\\\)",   // APC sequences (kitty graphics / TUI notifications)
        "\u{1b}P[^\u{07}\u{1b}]*(?:\u{07}|\u{1b}\\\\)",   // DCS sequences
        "\u{1b}\\[[0-9:;<=>?]*[ -/]*[@-~]",              // CSI color/cursor/private mode sequences (incl. colon subparams)
        "\u{1b}[@-Z\\\\-_]",                             // 2-byte ESC sequences
        "\\[[0-9:;?]{1,48}[A-Za-z]",                     // Unprefixed CSI codes (e.g. [38;2;245;159;90m, [38:2:0:0:0m, [0m)
        "\\]8;;[^\n]*",                                  // Leftover OSC 8 markers if ESC was stripped
    ]

    public static func clean(_ text: String) -> String {
        var result = text.replacingOccurrences(of: "\r\n", with: "\n")
        for pattern in patterns {
            result = result.replacingOccurrences(of: pattern, with: "", options: .regularExpression)
        }
        result = result
            .replacingOccurrences(of: "\r", with: "")
            .replacingOccurrences(of: "\u{1b}", with: "")
            .replacingOccurrences(of: "\u{07}", with: "")
            .replacingOccurrences(of: "\u{08}", with: "")
        // Collapse excessive blank lines from TUI screen clears into clean paragraphs
        result = result.replacingOccurrences(of: "\n{3,}", with: "\n\n", options: .regularExpression)
        return result.trimmingCharacters(in: .newlines)
    }
}
