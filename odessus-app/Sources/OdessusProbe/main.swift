import Foundation
import OdessusKit

// Headless end-to-end check against the real control-plane adapter.
// Exit codes: 0 ok, 1 adapter error, 2 adapter could not be found/started.

let bundled = ProcessInfo.processInfo.environment["ODESSUS_REPO"]
guard let launch = LaunchResolver.resolve(
    environment: ProcessInfo.processInfo.environment,
    bundledRepositoryPath: bundled,
    home: FileManager.default.homeDirectoryForCurrentUser,
    isExecutable: { FileManager.default.isExecutableFile(atPath: $0) }
) else {
    FileHandle.standardError.write(Data("adapter not found: set ODESSUS_REPO or ODESSUS_TUI_ADAPTER\n".utf8))
    exit(2)
}

let client = AdapterClient(transport: ProcessTransport(launch: launch))
do {
    try await client.start()
    let overview = try await client.overview()
    let sessions = try await client.sessions()
    let approvals = try await client.approvals()
    print("protocol: \(Wire.protocolVersion)")
    print("overview.status: \(overview.status)\(overview.reason.map { " (\($0))" } ?? "")")
    if let backend = overview.hostBackend {
        let label = backend.mode.map { IsolationLabel.describe($0).title } ?? "none"
        print("host_backend: \(label) ready=\(backend.ready.map(String.init(describing:)) ?? "nil")")
    }
    print("sessions: \(sessions.status) count=\(sessions.sessions?.count ?? 0)")
    print("approvals: \(approvals.status) count=\(approvals.approvals?.count ?? 0)")
    await client.close()
} catch {
    FileHandle.standardError.write(Data("probe failed: \(error.localizedDescription)\n".utf8))
    await client.close()
    exit(1)
}
