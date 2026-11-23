import XCTest
@testable import CMNDKit

final class LaunchResolverTests: XCTestCase {
    let home = URL(filePath: "/Users/tester")

    func resolve(
        _ environment: [String: String] = [:],
        bundled: String? = nil,
        executables: Set<String> = []
    ) -> LaunchConfiguration? {
        LaunchResolver.resolve(
            environment: environment,
            bundledRepositoryPath: bundled,
            home: home,
            isExecutable: { executables.contains($0) }
        )
    }

    func testExplicitAdapterBinaryWinsAndMatchesTheTui() throws {
        let config = try XCTUnwrap(resolve(
            ["CMND_TUI_ADAPTER": "/opt/cmnd/bin/cmnd"],
            bundled: "/repo",
            executables: ["/opt/cmnd/bin/cmnd", "/opt/homebrew/bin/uv"]
        ))
        XCTAssertEqual(config.executable.path, "/opt/cmnd/bin/cmnd")
        XCTAssertEqual(config.arguments, ["tui-adapter"])
    }

    func testRepositoryCheckoutRunsThroughUv() throws {
        let config = try XCTUnwrap(resolve(bundled: "/Users/tester/Dev/CMND", executables: ["/Users/tester/.local/bin/uv"]))
        XCTAssertEqual(config.executable.path, "/Users/tester/.local/bin/uv")
        XCTAssertEqual(config.arguments, ["run", "--project", "/Users/tester/Dev/CMND", "cmnd", "tui-adapter"])
        XCTAssertEqual(config.workingDirectory?.path, "/Users/tester/Dev/CMND")
    }

    func testEnvironmentRepositoryOverridesBundledPath() throws {
        let config = try XCTUnwrap(resolve(["CMND_REPO": "/a"], bundled: "/b", executables: ["/opt/homebrew/bin/uv"]))
        XCTAssertTrue(config.arguments.contains("/a"))
    }

    func testRelativePathsAreNeverTrusted() {
        XCTAssertNil(resolve(["CMND_TUI_ADAPTER": "cmnd"], executables: ["cmnd"]))
        XCTAssertNil(resolve(["CMND_REPO": "../repo"], executables: ["/opt/homebrew/bin/uv"]))
    }

    func testNothingFoundReturnsNilInsteadOfGuessing() {
        XCTAssertNil(resolve())
    }

    func testChildEnvironmentIsMinimal() throws {
        let config = try XCTUnwrap(resolve(bundled: "/repo", executables: ["/opt/homebrew/bin/uv"]))
        XCTAssertEqual(Set(config.environment.keys), ["HOME", "PATH"])
    }

    func testIdentityPassesThroughButSecretsDoNot() throws {
        let config = try XCTUnwrap(resolve(
            ["USER": "subham", "LOGNAME": "subham", "TMPDIR": "/tmp/x", "ANTHROPIC_API_KEY": "sk-secret", "GITHUB_TOKEN": "t"],
            bundled: "/repo",
            executables: ["/opt/homebrew/bin/uv"]
        ))
        XCTAssertEqual(config.environment["USER"], "subham")
        XCTAssertEqual(config.environment["TMPDIR"], "/tmp/x")
        XCTAssertNil(config.environment["ANTHROPIC_API_KEY"])
        XCTAssertNil(config.environment["GITHUB_TOKEN"])
    }
}
