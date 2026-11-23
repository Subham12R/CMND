import Foundation

/// One JSON document per line, both directions. Abstracted so the client can be
/// tested without spawning a process.
public protocol LineTransport: Sendable {
    func start() async throws -> AsyncThrowingStream<String, any Error>
    func send(_ line: String) async throws
    func close() async
}

/// Runs the adapter as a child process (`odessus tui-adapter`).
public final class ProcessTransport: LineTransport, @unchecked Sendable {
    private let launch: LaunchConfiguration
    private let lock = NSLock()
    private var process: Process?
    private var input: FileHandle?

    public init(launch: LaunchConfiguration) {
        self.launch = launch
    }

    public func start() async throws -> AsyncThrowingStream<String, any Error> {
        let process = Process()
        process.executableURL = launch.executable
        process.arguments = launch.arguments
        process.currentDirectoryURL = launch.workingDirectory
        process.environment = launch.environment
        let stdin = Pipe()
        let stdout = Pipe()
        process.standardInput = stdin
        process.standardOutput = stdout
        // Never inherit or buffer stderr: an unread pipe would eventually stall the child.
        process.standardError = FileHandle.nullDevice
        do {
            try process.run()
        } catch {
            throw AdapterClientError.launchFailed(error.localizedDescription)
        }
        lock.withLock {
            self.process = process
            self.input = stdin.fileHandleForWriting
        }
        let reader = stdout.fileHandleForReading
        return AsyncThrowingStream { continuation in
            let task = Task {
                do {
                    for try await line in reader.bytes.lines {
                        continuation.yield(line)
                    }
                    continuation.finish()
                } catch {
                    continuation.finish(throwing: error)
                }
            }
            continuation.onTermination = { _ in task.cancel() }
        }
    }

    public func send(_ line: String) async throws {
        guard let handle = lock.withLock({ input }) else { throw AdapterClientError.notStarted }
        try handle.write(contentsOf: Data((line + "\n").utf8))
    }

    public func close() async {
        let (process, input) = lock.withLock { () -> (Process?, FileHandle?) in
            defer { self.process = nil; self.input = nil }
            return (self.process, self.input)
        }
        // EOF on stdin is the adapter's normal shutdown signal (it stops owned sessions).
        try? input?.close()
        if let process, process.isRunning {
            try? await Task.sleep(for: .milliseconds(300))
            if process.isRunning { process.terminate() }
        }
    }
}
