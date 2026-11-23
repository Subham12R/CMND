// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "CMNDAppleVM",
    platforms: [.macOS(.v13)],
    products: [
        .executable(name: "cmnd-apple-vm", targets: ["CMNDAppleVM"]),
    ],
    targets: [
        .target(name: "CMNDAppleVMCore"),
        .executableTarget(
            name: "CMNDAppleVM",
            dependencies: ["CMNDAppleVMCore"]
        ),
        .testTarget(
            name: "CMNDAppleVMTests",
            dependencies: ["CMNDAppleVMCore"]
        ),
    ]
)
