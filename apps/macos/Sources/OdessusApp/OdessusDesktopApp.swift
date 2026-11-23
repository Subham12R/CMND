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
                .preferredColorScheme(model.appearanceMode.colorScheme)
                .frame(minWidth: 860, minHeight: 540)
                .task { await model.connect() }
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 1180, height: 760)
        .commands { AppCommands(model: model) }

        Settings {
            SettingsView()
                .environment(model)
                .preferredColorScheme(model.appearanceMode.colorScheme)
        }
    }
}
