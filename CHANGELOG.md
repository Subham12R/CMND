# Changelog

All notable changes to **CMND** will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Open-source release under the **MIT License** (`LICENSE`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, GitHub issue & PR templates).
- Rebranded project to **CMND** — *Command center for all your harnesses*.
- Consecutive multi-harness pipelines (`StageSpec`) with single-writer `stage_lock` fencing.
- Unified Merkle session memory (`.cmnd/session_memory.json`) with incremental subtree pruning, error provenance (`cmnd tree trace-error`), and safe rollback (`cmnd tree rollback`).
- Native macOS SwiftUI desktop app (`apps/macos/`) with multi-pane Herder terminal grid, floating prompt composer, Custom Needs popover, Merkle Inspector, and Light/Dark/Auto themes.
- Prompt-aware policy classification (`WorkKind`), custom presets (`ExecutionPreset`), and Docker Sandboxes (`sbx`) `direct_mount` / `clone` selection.
- Static Go HTTP/CONNECT egress proxy (`runtimes/egress-proxy/`) for allowlisted Docker container execution.
- Hash-chained tamper-evident session evidence (`cmnd evidence verify`).
- OpenTUI terminal operator shell (`apps/tui/`) over version-1 stdio JSON-RPC (`cmnd tui-adapter`).
- Apple `Virtualization.framework` helper (`runtimes/apple-vm/`) and static Linux arm64 Go guest agent (`runtimes/guest-agent/`).

## [0.1.0] - 2026-11-23

- Initial public open-source release of CMND.
