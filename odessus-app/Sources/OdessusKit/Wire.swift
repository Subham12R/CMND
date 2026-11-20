import Foundation

/// Constants mirroring `server/odessus/stdio.py` (PROTOCOL_VERSION = 1, 64 KiB bounds).
public enum Wire {
    public static let protocolVersion = 1
    public static let maxRequestBytes = 64 * 1024
    public static let maxResponseBytes = 64 * 1024
}

public struct AdapterErrorBody: Decodable, Sendable, Equatable {
    public let code: String
    public let message: String
}

struct RequestEnvelope: Encodable {
    let version: Int
    let id: String
    let method: String
    let params: JSONValue?
}

struct ResponseEnvelope: Decodable {
    let version: Int
    let id: String?
    let ok: Bool
    let result: JSONValue?
    let error: AdapterErrorBody?
}

public enum AdapterClientError: Error, Equatable, LocalizedError {
    case requestTooLarge
    case responseTooLarge
    case unsupportedVersion(Int)
    case timedOut(method: String)
    case disconnected
    case remote(code: String, message: String)
    case malformed(String)
    case notStarted
    case launchFailed(String)

    public var errorDescription: String? {
        switch self {
        case .requestTooLarge: "Request exceeds the 64 KiB protocol limit."
        case .responseTooLarge: "Adapter response exceeds the 64 KiB protocol limit."
        case .unsupportedVersion(let version): "Adapter speaks protocol \(version); this app needs \(Wire.protocolVersion)."
        case .timedOut(let method): "The adapter did not answer “\(method)” in time."
        case .disconnected: "The control-plane adapter disconnected."
        case .remote(_, let message): message
        case .malformed(let detail): "Unreadable adapter response: \(detail)"
        case .notStarted: "The adapter has not been started."
        case .launchFailed(let detail): "Could not start the adapter: \(detail)"
        }
    }
}
