import Foundation

/// Truthful display names for the adapter's isolation labels. The UI must never
/// make a weaker mode look stronger than the evidence says it was.
public struct IsolationDescription: Sendable, Equatable {
    public enum Strength: Sendable, Equatable { case none, bounded, container, microVM }
    public let title: String
    public let strength: Strength

    /// True only for modes with a hardware or hypervisor boundary.
    public var isStrong: Bool { strength == .microVM }
}

public enum IsolationLabel {
    public static func describe(_ mode: String) -> IsolationDescription {
        switch mode {
        case "trusted_host":
            .init(title: "Not isolated (trusted host)", strength: .none)
        case "wasmtime":
            .init(title: "WebAssembly sandbox", strength: .bounded)
        case "docker":
            .init(title: "Container (shared kernel)", strength: .container)
        case "docker_sandbox":
            .init(title: "MicroVM (Docker Sandboxes)", strength: .microVM)
        case "apple_virtualization":
            .init(title: "MicroVM (Apple Virtualization)", strength: .microVM)
        case "firecracker":
            .init(title: "MicroVM (Firecracker)", strength: .microVM)
        case "hyperv", "wsl2":
            .init(title: "VM (\(mode))", strength: .microVM)
        default:
            // Unknown labels are shown verbatim and never rated as isolated.
            .init(title: "Unknown mode: \(mode)", strength: .none)
        }
    }
}
