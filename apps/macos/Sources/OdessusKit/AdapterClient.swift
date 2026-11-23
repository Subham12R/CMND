import Foundation

/// Request/response client for the control-plane stdio adapter.
///
/// Every call is bounded: requests and responses are capped at 64 KiB, each
/// request times out, and a dropped transport fails all waiting callers instead
/// of leaving them hanging.
public actor AdapterClient {
    private let transport: any LineTransport
    private let timeout: Duration
    private var pending: [String: CheckedContinuation<JSONValue, any Error>] = [:]
    private var reader: Task<Void, Never>?
    private var started = false

    public init(transport: any LineTransport, timeout: Duration = .seconds(10)) {
        self.transport = transport
        self.timeout = timeout
    }

    /// Starts the transport and verifies the adapter speaks our protocol version.
    public func start() async throws {
        guard !started else { return }
        let lines = try await transport.start()
        started = true
        reader = Task { [weak self] in
            do {
                for try await line in lines { await self?.handle(line) }
                await self?.failAll(AdapterClientError.disconnected)
            } catch {
                await self?.failAll(AdapterClientError.disconnected)
            }
        }
        let reply = try await request("ping")
        let version = reply["protocol_version"].flatMap { value -> Int? in
            if case .number(let number) = value { return Int(number) }
            return nil
        }
        guard version == Wire.protocolVersion else {
            await close()
            throw AdapterClientError.unsupportedVersion(version ?? -1)
        }
    }

    public func request(_ method: String, params: JSONValue? = nil, timeout: Duration? = nil) async throws -> JSONValue {
        guard started else { throw AdapterClientError.notStarted }
        let id = UUID().uuidString
        let envelope = RequestEnvelope(version: Wire.protocolVersion, id: id, method: method, params: params)
        let data = try JSONEncoder().encode(envelope)
        guard data.count <= Wire.maxRequestBytes else { throw AdapterClientError.requestTooLarge }
        let line = String(decoding: data, as: UTF8.self)

        return try await withCheckedThrowingContinuation { continuation in
            pending[id] = continuation
            Task { [deadline = timeout ?? self.timeout] in
                try? await Task.sleep(for: deadline)
                self.expire(id, method: method)
            }
            Task {
                do { try await self.transport.send(line) } catch { self.fail(id, error) }
            }
        }
    }

    public func close() async {
        reader?.cancel()
        reader = nil
        started = false
        await transport.close()
        failAll(AdapterClientError.disconnected)
    }

    // MARK: - Private

    private func handle(_ line: String) {
        guard line.utf8.count <= Wire.maxResponseBytes else {
            // We cannot attribute an oversized line to a request id; fail what is waiting.
            failAll(AdapterClientError.responseTooLarge)
            return
        }
        let envelope: ResponseEnvelope
        do {
            envelope = try JSONDecoder().decode(ResponseEnvelope.self, from: Data(line.utf8))
        } catch {
            return // Not a protocol line; ignore rather than guess at an id.
        }
        guard let id = envelope.id, let continuation = pending.removeValue(forKey: id) else { return }
        guard envelope.version == Wire.protocolVersion else {
            continuation.resume(throwing: AdapterClientError.unsupportedVersion(envelope.version))
            return
        }
        if envelope.ok, let result = envelope.result {
            continuation.resume(returning: result)
        } else if let failure = envelope.error {
            continuation.resume(throwing: AdapterClientError.remote(code: failure.code, message: failure.message))
        } else {
            continuation.resume(throwing: AdapterClientError.malformed("ok response without a result"))
        }
    }

    private func expire(_ id: String, method: String) {
        pending.removeValue(forKey: id)?.resume(throwing: AdapterClientError.timedOut(method: method))
    }

    private func fail(_ id: String, _ error: any Error) {
        pending.removeValue(forKey: id)?.resume(throwing: error)
    }

    private func failAll(_ error: any Error) {
        let waiting = pending
        pending.removeAll()
        for continuation in waiting.values { continuation.resume(throwing: error) }
    }
}
