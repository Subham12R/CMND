import Foundation
import XCTest
@testable import OdessusAppleVMCore

final class HelperConfigurationTests: XCTestCase {
    func testParsesAndValidatesCompleteConfiguration() throws {
        try withTemporaryDirectory { root in
            let kernel = root.appendingPathComponent("Image")
            let template = root.appendingPathComponent("template.ext4")
            let copy = root.appendingPathComponent("copy.ext4")
            let workspace = root.appendingPathComponent("workspace", isDirectory: true)
            try Data("kernel".utf8).write(to: kernel)
            try Data("template".utf8).write(to: template)
            try Data("copy".utf8).write(to: copy)
            try FileManager.default.createDirectory(at: workspace, withIntermediateDirectories: false)

            let config = try HelperConfiguration.parse([
                "odessus-apple-vm",
                "--kernel", kernel.path,
                "--rootfs-template", template.path,
                "--rootfs-copy", copy.path,
                "--workspace", workspace.path,
                "--workspace-mode", "ro",
                "--memory-mib", "512",
                "--vcpus", "2",
                "--vsock-port", "1024",
            ])

            XCTAssertTrue(config.workspaceReadOnly)
            XCTAssertEqual(config.memoryMiB, 512)
            XCTAssertEqual(config.vcpus, 2)
            XCTAssertEqual(config.vsockPort, 1024)
        }
    }

    func testRejectsUnknownDuplicateAndRelativeOptions() {
        XCTAssertThrowsError(try HelperConfiguration.parse(["odessus-apple-vm", "--unknown", "x"]))
        XCTAssertThrowsError(try HelperConfiguration.parse(["odessus-apple-vm", "--kernel", "/a", "--kernel", "/b"]))
        XCTAssertThrowsError(try HelperConfiguration.parse(["odessus-apple-vm", "--kernel", "relative"]))
    }

    func testRejectsSameRootfsTemplateAndCopy() throws {
        try withTemporaryDirectory { root in
            let kernel = root.appendingPathComponent("Image")
            let image = root.appendingPathComponent("rootfs.ext4")
            let workspace = root.appendingPathComponent("workspace", isDirectory: true)
            try Data("kernel".utf8).write(to: kernel)
            try Data("image".utf8).write(to: image)
            try FileManager.default.createDirectory(at: workspace, withIntermediateDirectories: false)

            XCTAssertThrowsError(try HelperConfiguration.parse([
                "odessus-apple-vm",
                "--kernel", kernel.path,
                "--rootfs-template", image.path,
                "--rootfs-copy", image.path,
                "--workspace", workspace.path,
                "--workspace-mode", "rw",
                "--memory-mib", "512",
                "--vcpus", "2",
                "--vsock-port", "1024",
            ]))
        }
    }

    private func withTemporaryDirectory(_ body: (URL) throws -> Void) throws {
        let root = FileManager.default.temporaryDirectory
            .appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? FileManager.default.removeItem(at: root) }
        try body(root)
    }
}
