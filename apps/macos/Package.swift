// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "CMNDApp",
    platforms: [.macOS(.v14)],
    products: [
        .library(name: "CMNDKit", targets: ["CMNDKit"]),
        .executable(name: "CMNDApp", targets: ["CMNDApp"]),
        .executable(name: "cmnd-probe", targets: ["CMNDProbe"]),
    ],
    dependencies: [
        // Terminal emulator for agents' own interactive UIs.
        .package(url: "https://github.com/migueldeicaza/SwiftTerm", exact: "1.2.5"),
    ],
    targets: [
        // Protocol client + models. No UI, no policy: it only speaks the
        // versioned stdio JSON boundary owned by the Python control plane.
        .target(name: "CMNDKit"),
        .executableTarget(name: "CMNDApp", dependencies: [
            "CMNDKit",
            .product(name: "SwiftTerm", package: "SwiftTerm"),
        ]),
        // Headless end-to-end check against the real adapter.
        .executableTarget(name: "CMNDProbe", dependencies: ["CMNDKit"]),
        .testTarget(name: "CMNDKitTests", dependencies: ["CMNDKit"]),
    ]
)
