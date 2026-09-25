import Foundation
import OdessusAppleVMCore

private func readControlLine() throws -> String? {
    var data = Data()
    while data.count < maxControlFrameBytes {
        let chunk = try FileHandle.standardInput.read(upToCount: 1)
        guard let chunk, !chunk.isEmpty else {
            if data.isEmpty {
                return nil
            }
            throw ControlProtocolError.invalidRequest("control stream ended mid-frame")
        }
        if chunk[0] == 10 {
            guard let line = String(data: data, encoding: .utf8) else {
                throw ControlProtocolError.invalidJSON
            }
            return line
        }
        data.append(chunk[0])
    }
    throw ControlProtocolError.frameTooLarge
}

private func writeResponse(_ response: ControlResponse) throws {
    FileHandle.standardOutput.write(Data(try response.encodedLine().utf8))
}

func runHelper() {
    do {
        let configuration = try HelperConfiguration.parse(CommandLine.arguments)
        let session = VirtualMachineSession(configuration: configuration)
        let tracker = RequestTracker()
        var shutdownRequested = false

        defer { try? session.stop() }

        while !shutdownRequested, let line = try readControlLine() {
            var requestID = "unknown"
            do {
                let request = try ControlRequest.decode(line)
                requestID = request.id
                try tracker.accept(request.id)
                switch request.op {
                case .ready:
                    try session.start()
                    try writeResponse(.ready(id: request.id))
                case .exec:
                    try writeResponse(try session.execute(request))
                case .shutdown:
                    try session.stop()
                    try writeResponse(.shutdown(id: request.id))
                    shutdownRequested = true
                }
            } catch {
                try writeResponse(
                    ControlResponse(
                        id: requestID,
                        status: "failed",
                        error: String(describing: error)
                    )
                )
                throw error
            }
        }
    } catch {
        fputs("odessus-apple-vm: \(error)\n", stderr)
        Foundation.exit(70)
    }
}

runHelper()
