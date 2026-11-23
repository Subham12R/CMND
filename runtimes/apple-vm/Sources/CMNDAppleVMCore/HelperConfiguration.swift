import Foundation

public enum HelperConfigurationError: Error, Equatable, LocalizedError {
    case missingValue(String)
    case unknownOption(String)
    case duplicateOption(String)
    case invalidPath(String)
    case missingPath(String)
    case invalidValue(String)

    public var errorDescription: String? {
        switch self {
        case let .missingValue(option):
            return "missing value for \(option)"
        case let .unknownOption(option):
            return "unknown helper option: \(option)"
        case let .duplicateOption(option):
            return "duplicate helper option: \(option)"
        case let .invalidPath(path):
            return "helper path must be absolute: \(path)"
        case let .missingPath(path):
            return "helper path is missing or has the wrong type: \(path)"
        case let .invalidValue(value):
            return "invalid helper configuration value: \(value)"
        }
    }
}

public struct HelperConfiguration: Sendable {
    public let kernelURL: URL
    public let rootfsTemplateURL: URL
    public let rootfsCopyURL: URL
    public let workspaceURL: URL
    public let workspaceReadOnly: Bool
    public let memoryMiB: Int
    public let vcpus: Int
    public let vsockPort: UInt32

    public static func parse(_ arguments: [String]) throws -> HelperConfiguration {
        var values: [String: String] = [:]
        let options = Set([
            "--kernel",
            "--rootfs-template",
            "--rootfs-copy",
            "--workspace",
            "--workspace-mode",
            "--memory-mib",
            "--vcpus",
            "--vsock-port",
        ])
        var index = arguments.startIndex + 1
        while index < arguments.endIndex {
            let option = arguments[index]
            guard options.contains(option) else {
                throw HelperConfigurationError.unknownOption(option)
            }
            guard values[option] == nil else {
                throw HelperConfigurationError.duplicateOption(option)
            }
            let next = arguments.index(after: index)
            guard next < arguments.endIndex else {
                throw HelperConfigurationError.missingValue(option)
            }
            values[option] = arguments[next]
            index = arguments.index(after: next)
        }

        func required(_ option: String) throws -> String {
            guard let value = values[option], !value.isEmpty else {
                throw HelperConfigurationError.missingValue(option)
            }
            return value
        }

        func absoluteURL(_ option: String) throws -> URL {
            let path = try required(option)
            guard path.hasPrefix("/") else {
                throw HelperConfigurationError.invalidPath(path)
            }
            return URL(fileURLWithPath: path).standardizedFileURL
        }

        let kernelURL = try absoluteURL("--kernel")
        let rootfsTemplateURL = try absoluteURL("--rootfs-template")
        let rootfsCopyURL = try absoluteURL("--rootfs-copy")
        let workspaceURL = try absoluteURL("--workspace")
        let workspaceMode = try required("--workspace-mode")
        guard workspaceMode == "ro" || workspaceMode == "rw" else {
            throw HelperConfigurationError.invalidValue(workspaceMode)
        }

        func positiveInteger(_ option: String) throws -> Int {
            let value = try required(option)
            guard let integer = Int(value), integer > 0 else {
                throw HelperConfigurationError.invalidValue(value)
            }
            return integer
        }

        let memoryMiB = try positiveInteger("--memory-mib")
        let vcpus = try positiveInteger("--vcpus")
        let portValue = try positiveInteger("--vsock-port")
        guard portValue <= Int(UInt32.max) else {
            throw HelperConfigurationError.invalidValue(String(portValue))
        }

        let configuration = HelperConfiguration(
            kernelURL: kernelURL,
            rootfsTemplateURL: rootfsTemplateURL,
            rootfsCopyURL: rootfsCopyURL,
            workspaceURL: workspaceURL,
            workspaceReadOnly: workspaceMode == "ro",
            memoryMiB: memoryMiB,
            vcpus: vcpus,
            vsockPort: UInt32(portValue)
        )
        try configuration.validatePaths()
        return configuration
    }

    public func validatePaths(fileManager: FileManager = .default) throws {
        for (url, directory) in [
            (kernelURL, false),
            (rootfsTemplateURL, false),
            (rootfsCopyURL, false),
            (workspaceURL, true),
        ] {
            guard url.isFileURL, url.path.hasPrefix("/") else {
                throw HelperConfigurationError.invalidPath(url.path)
            }
            var isDirectory: ObjCBool = false
            guard fileManager.fileExists(atPath: url.path, isDirectory: &isDirectory),
                  isDirectory.boolValue == directory else {
                throw HelperConfigurationError.missingPath(url.path)
            }
        }
        guard rootfsTemplateURL.standardizedFileURL != rootfsCopyURL.standardizedFileURL else {
            throw HelperConfigurationError.invalidValue("rootfs copy must differ from template")
        }
    }
}
