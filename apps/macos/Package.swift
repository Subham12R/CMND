// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "OdessusApp",
    platforms: [.macOS(.v14)],
    products: [
        .library(name: "OdessusKit", targets: ["OdessusKit"]),
        .executable(name: "OdessusApp", targets: ["OdessusApp"]),
        .executable(name: "odessus-probe", targets: ["OdessusProbe"]),
    ],
    dependencies: [
        // Terminal emulator for agents' own interactive UIs.
        .package(url: "https://github.com/migueldeicaza/SwiftTerm", exact: "1.2.5"),
    ],
    targets: [
        // Protocol client + models. No UI, no policy: it only speaks the
        // versioned stdio JSON boundary owned by the Python control plane.
        .target(name: "OdessusKit"),
        .executableTarget(name: "OdessusApp", dependencies: [
            "OdessusKit",
            .product(name: "SwiftTerm", package: "SwiftTerm"),
        ]),
        // Headless end-to-end check against the real adapter.
        .executableTarget(name: "OdessusProbe", dependencies: ["OdessusKit"]),
        .testTarget(name: "OdessusKitTests", dependencies: ["OdessusKit"]),
    ]
)
