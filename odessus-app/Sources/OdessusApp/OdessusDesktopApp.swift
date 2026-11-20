import AppKit
import SwiftUI

@main
struct OdessusDesktopApp: App {
    @State private var model = AppModel()

    init() {
        // Lets a bare SwiftPM executable show a window and take focus; harmless in a bundle.
        NSApplication.shared.setActivationPolicy(.regular)
        NSApplication.shared.activate(ignoringOtherApps: true)
    }

    var body: some Scene {
        WindowGroup("Odessus") {
            ContentView()
                .environment(model)
                .frame(minWidth: 860, minHeight: 540)
                .task { await model.connect() }
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 1180, height: 760)
        .commands {
            CommandGroup(replacing: .newItem) {
                Button("New Session") { model.startNewSession() }
                    .keyboardShortcut("n")
            }
            CommandGroup(after: .toolbar) {
                Button("Refresh") { Task { await model.refresh() } }
                    .keyboardShortcut("r")
                Button(model.showsSidebar ? "Hide Sidebar" : "Show Sidebar") { model.showsSidebar.toggle() }
                    .keyboardShortcut("s", modifiers: [.control, .command])
                Button(model.showsInspector ? "Hide Changes" : "Show Changes") { model.showsInspector.toggle() }
                    .keyboardShortcut("i", modifiers: [.option, .command])
            }
        }

        Settings {
            SettingsView()
                .environment(model)
        }
    }
}
