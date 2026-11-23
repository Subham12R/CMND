// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "OdessusAppleVM",
    platforms: [.macOS(.v13)],
    products: [
        .executable(name: "odessus-apple-vm", targets: ["OdessusAppleVM"]),
    ],
    targets: [
        .target(name: "OdessusAppleVMCore"),
        .executableTarget(
            name: "OdessusAppleVM",
            dependencies: ["OdessusAppleVMCore"]
        ),
        .testTarget(
            name: "OdessusAppleVMTests",
            dependencies: ["OdessusAppleVMCore"]
        ),
    ]
)
