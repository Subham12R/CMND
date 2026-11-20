import Foundation

public struct LaunchConfiguration: Sendable, Equatable {
    public let executable: URL
    public let arguments: [String]
    public let workingDirectory: URL?
    public let environment: [String: String]
}

/// Finds how to start the adapter. Everything must be an absolute path; a
/// GUI app does not inherit the shell's PATH, so nothing is resolved by name.
public enum LaunchResolver {
    public static let adapterArguments = ["tui-adapter"]
    public static let passthroughKeys = ["USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"]

    /// Order: explicit `ODESSUS_TUI_ADAPTER` binary (matches the TUI), then a
    /// repository checkout (`ODESSUS_REPO` or the path baked into the bundle)
    /// run through `uv`, then well-known install directories.
    public static func resolve(
        environment: [String: String],
        bundledRepositoryPath: String?,
        home: URL,
        isExecutable: (String) -> Bool
    ) -> LaunchConfiguration? {
        var childEnvironment = [
            "HOME": home.path,
            "PATH": [
                home.appending(path: ".local/bin").path,
                "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin",
            ].joined(separator: ":"),
        ]
        // Identity and locale only, never credentials. Agent CLIs need USER to
        // find their own keychain login (claude reports "Not logged in"
        // without it) and TMPDIR/locale to behave normally.
        for key in passthroughKeys {
            if let value = environment[key], !value.isEmpty { childEnvironment[key] = value }
        }

        if let binary = environment["ODESSUS_TUI_ADAPTER"], isAbsolute(binary), isExecutable(binary) {
            return .init(
                executable: URL(filePath: binary),
                arguments: adapterArguments,
                workingDirectory: nil,
                environment: childEnvironment
            )
        }

        let repository = environment["ODESSUS_REPO"] ?? bundledRepositoryPath
        if let repository, isAbsolute(repository) {
            let uvCandidates = [
                home.appending(path: ".local/bin/uv").path,
                "/opt/homebrew/bin/uv", "/usr/local/bin/uv",
            ]
            if let uv = uvCandidates.first(where: isExecutable) {
                return .init(
                    executable: URL(filePath: uv),
                    arguments: ["run", "--project", repository, "odessus"] + adapterArguments,
                    workingDirectory: URL(filePath: repository),
                    environment: childEnvironment
                )
            }
        }

        let installed = [
            home.appending(path: ".local/bin/odessus").path,
            "/opt/homebrew/bin/odessus", "/usr/local/bin/odessus",
        ]
        if let binary = installed.first(where: isExecutable) {
            return .init(
                executable: URL(filePath: binary),
                arguments: adapterArguments,
                workingDirectory: nil,
                environment: childEnvironment
            )
        }
        return nil
    }

    private static func isAbsolute(_ path: String) -> Bool { path.hasPrefix("/") }
}
