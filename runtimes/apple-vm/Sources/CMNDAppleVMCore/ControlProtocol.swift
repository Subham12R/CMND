import Foundation

public let controlProtocolVersion = 1
public let maxControlFrameBytes = 64 * 1024
public let maxControlOutputBytes = 100_000

public enum ControlProtocolError: Error, Equatable, LocalizedError {
    case invalidJSON
    case invalidObject
    case frameTooLarge
    case unsupportedVersion
    case unexpectedField(String)
    case invalidRequest(String)
    case duplicateRequestID

    public var errorDescription: String? {
        switch self {
        case .invalidJSON:
            return "control frame is not valid JSON"
        case .invalidObject:
            return "control frame must be a JSON object"
        case .frameTooLarge:
            return "control frame exceeds 65536 bytes"
        case .unsupportedVersion:
            return "control protocol version is unsupported"
        case let .unexpectedField(field):
            return "control frame contains unexpected field: \(field)"
        case let .invalidRequest(reason):
            return "invalid control request: \(reason)"
        case .duplicateRequestID:
            return "control request id was already used"
        }
    }
}

public struct ControlRequest: Codable, Sendable {
    public enum Operation: String, Codable, Sendable {
        case ready
        case exec
        case shutdown
    }

    public let version: Int
    public let id: String
    public let op: Operation
    public let argv: [String]?
    public let cwd: String?
    public let timeoutMS: Int?
    public let maxOutputBytes: Int?

    private enum CodingKeys: String, CodingKey, CaseIterable {
        case version
        case id
        case op
        case argv
        case cwd
        case timeoutMS = "timeout_ms"
        case maxOutputBytes = "max_output_bytes"
    }

    public init(
        version: Int = controlProtocolVersion,
        id: String,
        op: Operation,
        argv: [String]? = nil,
        cwd: String? = nil,
        timeoutMS: Int? = nil,
        maxOutputBytes: Int? = nil
    ) {
        self.version = version
        self.id = id
        self.op = op
        self.argv = argv
        self.cwd = cwd
        self.timeoutMS = timeoutMS
        self.maxOutputBytes = maxOutputBytes
    }

    public static func decode(_ line: String) throws -> ControlRequest {
        let data = Data(line.utf8)
        guard data.count <= maxControlFrameBytes else {
            throw ControlProtocolError.frameTooLarge
        }

        let object: Any
        do {
            object = try JSONSerialization.jsonObject(with: data)
        } catch {
            throw ControlProtocolError.invalidJSON
        }
        guard let dictionary = object as? [String: Any] else {
            throw ControlProtocolError.invalidObject
        }

        let allowed = Set(CodingKeys.allCases.map(\.stringValue))
        if let field = dictionary.keys.first(where: { !allowed.contains($0) }) {
            throw ControlProtocolError.unexpectedField(field)
        }

        let request: ControlRequest
        do {
            request = try JSONDecoder().decode(ControlRequest.self, from: data)
        } catch {
            throw ControlProtocolError.invalidRequest("required fields are missing or have the wrong type")
        }
        try request.validate()
        return request
    }

    public func encodedLine() throws -> String {
        try validate()
        let data = try JSONEncoder().encode(self)
        guard data.count + 1 <= maxControlFrameBytes else {
            throw ControlProtocolError.frameTooLarge
        }
        return String(decoding: data, as: UTF8.self) + "\n"
    }

    private func validate() throws {
        guard version == controlProtocolVersion else {
            throw ControlProtocolError.unsupportedVersion
        }
        guard !id.isEmpty, id.utf8.count <= 128 else {
            throw ControlProtocolError.invalidRequest("id must contain 1 to 128 bytes")
        }

        switch op {
        case .ready, .shutdown:
            guard argv == nil, cwd == nil, timeoutMS == nil, maxOutputBytes == nil else {
                throw ControlProtocolError.invalidRequest("\(op.rawValue) does not accept execution fields")
            }
        case .exec:
            guard let argv, !argv.isEmpty else {
                throw ControlProtocolError.invalidRequest("argv must not be empty")
            }
            guard argv.allSatisfy({ !$0.isEmpty && $0.utf8.count <= 4096 }) else {
                throw ControlProtocolError.invalidRequest("argv entries must contain 1 to 4096 bytes")
            }
            guard let cwd, cwd.hasPrefix("/") else {
                throw ControlProtocolError.invalidRequest("cwd must be an absolute path")
            }
            guard let timeoutMS, (1...120_000).contains(timeoutMS) else {
                throw ControlProtocolError.invalidRequest("timeout_ms must be between 1 and 120000")
            }
            guard let maxOutputBytes, (1...maxControlOutputBytes).contains(maxOutputBytes) else {
                throw ControlProtocolError.invalidRequest("max_output_bytes must be between 1 and 100000")
            }
        }
    }
}

public struct ControlResponse: Codable, Sendable {
    public let version: Int
    public let id: String
    public let status: String
    public let isolationMode: String?
    public let exitCode: Int?
    public let stdout: String?
    public let stderr: String?
    public let outputTruncated: Bool?
    public let error: String?

    private enum CodingKeys: String, CodingKey, CaseIterable {
        case version
        case id
        case status
        case isolationMode = "isolation_mode"
        case exitCode = "exit_code"
        case stdout
        case stderr
        case outputTruncated = "output_truncated"
        case error
    }

    public init(
        version: Int = controlProtocolVersion,
        id: String,
        status: String,
        isolationMode: String? = nil,
        exitCode: Int? = nil,
        stdout: String? = nil,
        stderr: String? = nil,
        outputTruncated: Bool? = nil,
        error: String? = nil
    ) {
        self.version = version
        self.id = id
        self.status = status
        self.isolationMode = isolationMode
        self.exitCode = exitCode
        self.stdout = stdout
        self.stderr = stderr
        self.outputTruncated = outputTruncated
        self.error = error
    }

    public static func decode(_ line: String) throws -> ControlResponse {
        let data = Data(line.utf8)
        guard data.count <= maxControlFrameBytes else {
            throw ControlProtocolError.frameTooLarge
        }
        let object: Any
        do {
            object = try JSONSerialization.jsonObject(with: data)
        } catch {
            throw ControlProtocolError.invalidJSON
        }
        guard let dictionary = object as? [String: Any] else {
            throw ControlProtocolError.invalidObject
        }
        let allowed = Set(CodingKeys.allCases.map(\.stringValue))
        if let field = dictionary.keys.first(where: { !allowed.contains($0) }) {
            throw ControlProtocolError.unexpectedField(field)
        }
        let response: ControlResponse
        do {
            response = try JSONDecoder().decode(ControlResponse.self, from: data)
        } catch {
            throw ControlProtocolError.invalidRequest("response fields have the wrong type")
        }
        guard response.version == controlProtocolVersion else {
            throw ControlProtocolError.unsupportedVersion
        }
        guard !response.id.isEmpty, response.id.utf8.count <= 128 else {
            throw ControlProtocolError.invalidRequest("response id must contain 1 to 128 bytes")
        }
        return response
    }

    public static func execution(
        id: String,
        status: String,
        exitCode: Int?,
        stdout: String?,
        stderr: String?,
        outputTruncated: Bool,
        error: String? = nil
    ) -> ControlResponse {
        ControlResponse(
            id: id,
            status: status,
            isolationMode: "apple_virtualization",
            exitCode: exitCode,
            stdout: stdout,
            stderr: stderr,
            outputTruncated: outputTruncated,
            error: error
        )
    }

    public static func shutdown(id: String) -> ControlResponse {
        ControlResponse(id: id, status: "shutdown")
    }

    public static func ready(id: String) -> ControlResponse {
        ControlResponse(
            version: controlProtocolVersion,
            id: id,
            status: "ready",
            isolationMode: "apple_virtualization",
            exitCode: nil,
            stdout: nil,
            stderr: nil,
            outputTruncated: nil,
            error: nil
        )
    }

    public func encodedLine() throws -> String {
        let data = try JSONEncoder().encode(self)
        guard data.count + 1 <= maxControlFrameBytes else {
            throw ControlProtocolError.frameTooLarge
        }
        return String(decoding: data, as: UTF8.self) + "\n"
    }
}

public final class RequestTracker: @unchecked Sendable {
    private var ids: Set<String> = []

    public init() {}

    public func accept(_ id: String) throws {
        guard ids.insert(id).inserted else {
            throw ControlProtocolError.duplicateRequestID
        }
    }
}
