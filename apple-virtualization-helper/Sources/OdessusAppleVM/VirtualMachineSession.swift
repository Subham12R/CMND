import Darwin
import Dispatch
import Foundation
import OdessusAppleVMCore
import Virtualization

private let vmStartupTimeout: TimeInterval = 20
private let vmShutdownTimeout: TimeInterval = 10
private let socketIOTimeout: TimeInterval = 30

private enum VirtualMachineSessionError: Error, LocalizedError {
    case alreadyStarted
    case notStarted
    case missingSocketDevice
    case guestNotReady
    case socketClosed
    case operationTimedOut(String)
    case invalidGuestResponse
    case systemCall(String)

    var errorDescription: String? {
        switch self {
        case .alreadyStarted:
            return "Apple VM is already started"
        case .notStarted:
            return "Apple VM is not started"
        case .missingSocketDevice:
            return "Apple VM has no virtio socket device"
        case .guestNotReady:
            return "Apple VM guest agent did not become ready"
        case .socketClosed:
            return "Apple VM guest socket closed"
        case let .operationTimedOut(operation):
            return "Apple VM operation timed out: \(operation)"
        case .invalidGuestResponse:
            return "Apple VM guest returned an invalid response"
        case let .systemCall(operation):
            return "Apple VM system call failed: \(operation)"
        }
    }
}

private final class ResultBox<Value>: @unchecked Sendable {
    private let lock = NSLock()
    private var result: Result<Value, Error>?

    func set(_ result: Result<Value, Error>) {
        lock.lock()
        self.result = result
        lock.unlock()
    }

    func get() -> Result<Value, Error>? {
        lock.lock()
        defer { lock.unlock() }
        return result
    }
}

private func waitForResult<Value>(
    operation: (@escaping (Result<Value, Error>) -> Void) -> Void,
    timeout: TimeInterval,
    name: String
) throws -> Value {
    let semaphore = DispatchSemaphore(value: 0)
    let box = ResultBox<Value>()
    operation { result in
        box.set(result)
        semaphore.signal()
    }
    guard semaphore.wait(timeout: .now() + timeout) == .success else {
        throw VirtualMachineSessionError.operationTimedOut(name)
    }
    guard let result = box.get() else {
        throw VirtualMachineSessionError.systemCall("missing \(name) result")
    }
    return try result.get()
}

final class VirtualMachineSession: NSObject, VZVirtualMachineDelegate {
    private let configuration: HelperConfiguration
    private let vmQueue = DispatchQueue(label: "com.odessus.apple-vm")
    private var virtualMachine: VZVirtualMachine?
    private var socketConnection: VZVirtioSocketConnection?

    init(configuration: HelperConfiguration) {
        self.configuration = configuration
    }

    func start() throws {
        guard virtualMachine == nil else {
            throw VirtualMachineSessionError.alreadyStarted
        }
        try configuration.validatePaths()

        let machineConfiguration = VZVirtualMachineConfiguration()
        machineConfiguration.cpuCount = configuration.vcpus
        machineConfiguration.memorySize = UInt64(configuration.memoryMiB) * 1024 * 1024

        let bootLoader = VZLinuxBootLoader(kernelURL: configuration.kernelURL)
        bootLoader.commandLine = "console=hvc0 tsc=reliable root=/dev/vda rootfstype=ext4 rw rootwait init=/sbin/init"
        let initrdURL = configuration.kernelURL
            .deletingLastPathComponent()
            .appendingPathComponent("initrd")
        let hasInitrd = FileManager.default.fileExists(atPath: initrdURL.path)
        fputs("odessus-apple-vm: initrd=\(initrdURL.path) exists=\(hasInitrd)\n", stderr)
        if hasInitrd {
            bootLoader.initialRamdiskURL = initrdURL
        }
        machineConfiguration.bootLoader = bootLoader

        let rootfsAttachment = try VZDiskImageStorageDeviceAttachment(
            url: configuration.rootfsCopyURL,
            readOnly: false
        )
        machineConfiguration.storageDevices = [
            VZVirtioBlockDeviceConfiguration(attachment: rootfsAttachment)
        ]

        let sharedDirectory = VZSharedDirectory(
            url: configuration.workspaceURL,
            readOnly: configuration.workspaceReadOnly
        )
        let filesystem = VZVirtioFileSystemDeviceConfiguration(tag: "workspace")
        filesystem.share = VZSingleDirectoryShare(directory: sharedDirectory)
        machineConfiguration.directorySharingDevices = [filesystem]
        machineConfiguration.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
        machineConfiguration.socketDevices = [VZVirtioSocketDeviceConfiguration()]
        let serialPort = VZVirtioConsoleDeviceSerialPortConfiguration()
        let consoleURL = configuration.rootfsCopyURL
            .deletingLastPathComponent()
            .appendingPathComponent("vm-console.log")
        serialPort.attachment = try VZFileSerialPortAttachment(
            url: consoleURL,
            append: false
        )
        machineConfiguration.serialPorts = [serialPort]
        machineConfiguration.networkDevices = []
        machineConfiguration.platform = VZGenericPlatformConfiguration()
        try machineConfiguration.validate()

        let machine = VZVirtualMachine(
            configuration: machineConfiguration,
            queue: vmQueue
        )
        vmQueue.sync { machine.delegate = self }
        fputs("odessus-apple-vm: starting VM\n", stderr)
        try waitForResult(
            operation: { completion in
                vmQueue.async {
                    machine.start { result in
                        fputs("odessus-apple-vm: VM start result: \(result)\n", stderr)
                        completion(result)
                    }
                }
            },
            timeout: vmStartupTimeout,
            name: "VM start"
        ) as Void
        virtualMachine = machine

        let socketDevice = try vmQueue.sync {
            guard let device = machine.socketDevices.first as? VZVirtioSocketDevice else {
                throw VirtualMachineSessionError.missingSocketDevice
            }
            return device
        }
        let vsockPort = configuration.vsockPort
        fputs("odessus-apple-vm: connecting vsock\n", stderr)
        let connectionDeadline = Date().addingTimeInterval(vmStartupTimeout)
        var connection: VZVirtioSocketConnection?
        var lastConnectionError: Error?
        while connection == nil {
            let remaining = connectionDeadline.timeIntervalSinceNow
            guard remaining > 0 else {
                throw lastConnectionError
                    ?? VirtualMachineSessionError.operationTimedOut(
                        "guest socket connection"
                    )
            }
            do {
                connection = try waitForResult(
                    operation: { completion in
                        vmQueue.async {
                            socketDevice.connect(
                                toPort: vsockPort,
                                completionHandler: completion
                            )
                        }
                    },
                    timeout: min(remaining, 1),
                    name: "guest socket connection"
                )
            } catch {
                lastConnectionError = error
                Thread.sleep(forTimeInterval: min(0.1, remaining))
            }
        }
        guard let connection else {
            throw VirtualMachineSessionError.socketClosed
        }
        socketConnection = connection

        let readyRequest = ControlRequest(id: "guest-ready", op: .ready)
        try send(readyRequest.encodedLine())
        let response = try receive()
        guard response.id == readyRequest.id, response.status == "ready" else {
            try? stop()
            throw VirtualMachineSessionError.guestNotReady
        }
    }

    func execute(_ request: ControlRequest) throws -> ControlResponse {
        guard virtualMachine != nil, socketConnection != nil else {
            throw VirtualMachineSessionError.notStarted
        }
        guard request.op == .exec else {
            throw ControlProtocolError.invalidRequest("only exec is valid after readiness")
        }
        try send(request.encodedLine())
        let response = try receive()
        guard response.id == request.id else {
            throw ControlProtocolError.invalidRequest("guest response id does not match request")
        }
        return ControlResponse(
            id: response.id,
            status: response.status,
            isolationMode: "apple_virtualization",
            exitCode: response.exitCode,
            stdout: response.stdout,
            stderr: response.stderr,
            outputTruncated: response.outputTruncated,
            error: response.error
        )
    }

    func stop() throws {
        if let connection = socketConnection {
            vmQueue.sync { connection.close() }
        }
        socketConnection = nil
        guard let machine = virtualMachine else {
            return
        }
        let canStop = vmQueue.sync { machine.canStop }
        guard canStop else {
            virtualMachine = nil
            return
        }
        try waitForResult(
            operation: { completion in
                vmQueue.async {
                    machine.stop { error in
                        if let error {
                            completion(.failure(error))
                        } else {
                            completion(.success(()))
                        }
                    }
                }
            },
            timeout: vmShutdownTimeout,
            name: "VM stop"
        ) as Void
        virtualMachine = nil
    }

    func guestDidStop(_ virtualMachine: VZVirtualMachine) {
        fputs("odessus-apple-vm: guest stopped\n", stderr)
    }

    func virtualMachine(_ virtualMachine: VZVirtualMachine, didStopWithError error: Error) {
        fputs("odessus-apple-vm: VM stopped with error: \(error)\n", stderr)
    }

    private func send(_ line: String) throws {
        guard let connection = socketConnection else {
            throw VirtualMachineSessionError.socketClosed
        }
        let data = Data(line.utf8)
        guard data.count <= maxControlFrameBytes else {
            throw ControlProtocolError.frameTooLarge
        }
        try write(data, fileDescriptor: connection.fileDescriptor)
    }

    private func receive() throws -> ControlResponse {
        guard let connection = socketConnection else {
            throw VirtualMachineSessionError.socketClosed
        }
        let line = try readLine(
            fileDescriptor: connection.fileDescriptor,
            timeout: socketIOTimeout
        )
        return try ControlResponse.decode(line)
    }

    private func waitFor(
        fileDescriptor: Int32,
        events: Int16,
        deadline: Date
    ) throws {
        while true {
            let remaining = deadline.timeIntervalSinceNow
            guard remaining > 0 else {
                throw VirtualMachineSessionError.operationTimedOut("guest socket I/O")
            }
            var descriptor = Darwin.pollfd(
                fd: fileDescriptor,
                events: events,
                revents: 0
            )
            let timeoutMilliseconds = Int32(
                min(max(remaining * 1000, 1), Double(Int32.max))
            )
            let result = withUnsafeMutablePointer(to: &descriptor) {
                Darwin.poll($0, 1, timeoutMilliseconds)
            }
            if result > 0 {
                return
            }
            if result < 0, errno != EINTR {
                throw VirtualMachineSessionError.systemCall("poll")
            }
        }
    }

    private func write(_ data: Data, fileDescriptor: Int32) throws {
        let deadline = Date().addingTimeInterval(socketIOTimeout)
        var offset = 0
        while offset < data.count {
            try waitFor(
                fileDescriptor: fileDescriptor,
                events: Int16(POLLOUT),
                deadline: deadline
            )
            let written = data.withUnsafeBytes { rawBuffer in
                Darwin.write(
                    fileDescriptor,
                    rawBuffer.baseAddress!.advanced(by: offset),
                    data.count - offset
                )
            }
            if written > 0 {
                offset += written
            } else if written < 0, errno == EINTR || errno == EAGAIN {
                continue
            } else {
                throw VirtualMachineSessionError.systemCall("write")
            }
        }
    }

    private func readLine(fileDescriptor: Int32, timeout: TimeInterval) throws -> String {
        let deadline = Date().addingTimeInterval(timeout)
        var data = Data()
        while data.count < maxControlFrameBytes {
            try waitFor(
                fileDescriptor: fileDescriptor,
                events: Int16(POLLIN),
                deadline: deadline
            )
            var byte: UInt8 = 0
            let count = withUnsafeMutableBytes(of: &byte) { buffer in
                Darwin.read(fileDescriptor, buffer.baseAddress, 1)
            }
            if count == 0 {
                throw VirtualMachineSessionError.socketClosed
            }
            if count < 0, errno == EINTR || errno == EAGAIN {
                continue
            }
            if count < 0 {
                throw VirtualMachineSessionError.systemCall("read")
            }
            if byte == 10 {
                guard let line = String(data: data, encoding: .utf8) else {
                    throw ControlProtocolError.invalidJSON
                }
                return line
            }
            data.append(byte)
        }
        throw ControlProtocolError.frameTooLarge
    }
}
