import XCTest
@testable import OdessusKit

final class AgentStreamTests: XCTestCase {
    private func parse(_ lines: [String], chunked: Bool = false) -> AgentStreamParser {
        var parser = AgentStreamParser()
        let text = lines.joined(separator: "\n") + "\n"
        if chunked {
            // Split mid-line to prove partial lines wait for their newline.
            var index = text.startIndex
            while index < text.endIndex {
                let next = text.index(index, offsetBy: 7, limitedBy: text.endIndex) ?? text.endIndex
                parser.feed(String(text[index..<next]))
                index = next
            }
        } else {
            parser.feed(text)
        }
        return parser
    }

    func testClaudePartialDeltasStreamWithoutDuplicatingTheFinalMessage() {
        let parser = parse([
            #"{"type":"system","subtype":"init","model":"claude-sonnet"}"#,
            #"{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"Hel"}}}"#,
            #"{"type":"stream_event","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"lo"}}}"#,
            #"{"type":"assistant","message":{"content":[{"type":"text","text":"Hello"},{"type":"tool_use","name":"Bash","input":{"command":"ls -la"}}]}}"#,
            #"{"type":"user","message":{"content":[{"type":"tool_result","content":"a.txt","is_error":false}]}}"#,
            #"{"type":"result","subtype":"success","is_error":false,"result":"Hello","duration_ms":1500,"total_cost_usd":0.0123}"#,
        ], chunked: true)
        XCTAssertEqual(parser.events, [
            .status("Started · claude-sonnet"),
            .text("Hello"),
            .tool(name: "Bash", detail: "ls -la"),
            .toolResult("a.txt", isError: false),
            .status("Finished · 1.5s · $0.0123"),
        ])
    }

    func testClaudeWithoutPartialsUsesTheFullMessage() {
        let parser = parse([
            #"{"type":"assistant","message":{"content":[{"type":"text","text":"Done."}]}}"#,
        ])
        XCTAssertEqual(parser.events, [.text("Done.")])
    }

    func testCodexItems() {
        let parser = parse([
            #"{"type":"thread.started","thread_id":"t"}"#,
            #"{"type":"turn.started"}"#,
            #"{"type":"item.started","item":{"id":"1","type":"command_execution","command":"git status","status":"in_progress"}}"#,
            #"{"type":"item.completed","item":{"id":"1","type":"command_execution","command":"git status","aggregated_output":"clean","exit_code":0}}"#,
            #"{"type":"item.completed","item":{"id":"2","type":"agent_message","text":"All good."}}"#,
            #"{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":3}}"#,
        ])
        XCTAssertEqual(parser.events, [
            .status("Started"),
            .tool(name: "Shell", detail: "git status"),
            .toolResult("clean", isError: false),
            .text("All good."),
            .status("Finished · 10 in / 3 out tokens"),
        ])
    }

    func testGeminiDeltasMerge() {
        let parser = parse([
            #"{"type":"init","model":"gemini-2.5"}"#,
            #"{"type":"message","role":"user","content":"hi"}"#,
            #"{"type":"message","role":"assistant","content":"Hi ","delta":true}"#,
            #"{"type":"message","role":"assistant","content":"there","delta":true}"#,
            #"{"type":"tool_use","tool_name":"read_file","parameters":{"path":"a.md"}}"#,
            #"{"type":"tool_result","status":"error","output":"denied"}"#,
        ])
        XCTAssertEqual(parser.events, [
            .status("Started · gemini-2.5"),
            .text("Hi there"),
            .tool(name: "read_file", detail: "a.md"),
            .toolResult("denied", isError: true),
        ])
    }

    func testPlainTextAndUnknownJsonAreNeverInvented() {
        let parser = parse([
            "plain line one",
            "plain line two",
            #"{"type":"something_new","x":1}"#,
        ])
        XCTAssertEqual(parser.events, [.raw("plain line one\nplain line two\n")])
        XCTAssertEqual(parser.unrecognized, 1)
    }

    func testTrailingLineFlushesOnFinish() {
        var parser = AgentStreamParser()
        parser.feed("no newline yet")
        XCTAssertTrue(parser.events.isEmpty)
        parser.finish()
        XCTAssertEqual(parser.events, [.raw("no newline yet\n")])
    }

    func testErrorsSurface() {
        let parser = parse([
            #"{"type":"result","is_error":true,"result":"Credit balance too low"}"#,
            #"{"type":"turn.failed","error":{"message":"rate limited"}}"#,
        ])
        XCTAssertEqual(parser.events, [.error("Credit balance too low"), .error("rate limited")])
    }

    func testLoginFailureShowsOnceAsAnError() {
        let parser = parse([
            #"{"type":"assistant","message":{"model":"<synthetic>","content":[{"type":"text","text":"Not logged in · Please run /login"}]}}"#,
            #"{"type":"result","subtype":"success","is_error":true,"result":"Not logged in · Please run /login"}"#,
        ])
        XCTAssertEqual(parser.events, [.error("Not logged in · Please run /login")])
    }

    func testANSIScrubberRemovesColorAndHyperlinkCodes() {
        let raw = "\u{1b}[38;2;245;159;90m[Context]\u{1b}[39m \u{1b}]8;;https://example.com\u{1b}\\docs\u{1b}]8;;\u{1b}\\\r\nline 2"
        XCTAssertEqual(ANSIScrubber.clean(raw), "[Context] docs\nline 2")

        let belTerminated = "\u{1b}[1mTitle\u{1b}[0m \u{1b}]8;;file:///a\u{07}file\u{1b}]8;;\u{07}"
        XCTAssertEqual(ANSIScrubber.clean(belTerminated), "Title file")

        let markdown = "# Title\n```swift\nlet x = [1, 2]\n```\nNormal text"
        XCTAssertEqual(ANSIScrubber.clean(markdown), markdown)
    }
}
