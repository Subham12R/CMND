import Foundation
@testable import OdessusKit

/// In-memory adapter: each request line is passed to `handler`, whose returned
/// lines are delivered back. Returning nothing simulates a silent adapter.
final class ScriptedTransport: LineTransport, @unchecked Sendable {
    typealias Handler = @Sendable (_ method: String, _ id: String, _ params: JSONValue?) -> [String]

    private let handler: Handler
    private let lock = NSLock()
    private var continuation: AsyncThrowingStream<String, any Error>.Continuation?
    private(set) var sent: [String] = []

    init(_ handler: @escaping Handler) { self.handler = handler }

    func start() async throws -> AsyncThrowingStream<String, any Error> {
        let (stream, continuation) = AsyncThrowingStream<String, any Error>.makeStream()
        lock.withLock { self.continuation = continuation }
        return stream
    }

    func send(_ line: String) async throws {
        lock.withLock { sent.append(line) }
        let value = try JSONDecoder().decode(JSONValue.self, from: Data(line.utf8))
        guard case .string(let id)? = value["id"], case .string(let method)? = value["method"] else { return }
        for reply in handler(method, id, value["params"]) { emit(reply) }
    }

    func emit(_ line: String) {
        let continuation = lock.withLock { self.continuation }
        continuation?.yield(line)
    }

    func disconnect() { lock.withLock { continuation }?.finish() }
    func close() async { disconnect() }
}

func ok(_ id: String, _ result: String) -> String {
    #"{"version":1,"id":"\#(id)","ok":true,"result":\#(result)}"#
}

func failure(_ id: String, code: String, message: String) -> String {
    #"{"version":1,"id":"\#(id)","ok":false,"error":{"code":"\#(code)","message":"\#(message)"}}"#
}

/// Standard adapter that answers ping and delegates the rest.
func adapter(
    ping: String = #"{"protocol_version":1}"#,
    _ rest: @escaping @Sendable (String, String) -> [String] = { _, _ in [] }
) -> ScriptedTransport {
    ScriptedTransport { method, id, _ in
        method == "ping" ? [ok(id, ping)] : rest(method, id)
    }
}
