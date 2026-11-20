import SwiftUI

/// Every shortcut, in one place: the menu bar commands and the ⌘/ sheet.
enum Shortcut: CaseIterable, Identifiable {
    case newSession, settings, shortcuts
    case addAgent, focusNextPane, focusPreviousPane, stopSession
    case nextTab, previousTab, closeTab, tabByNumber
    case toggleSidebar, toggleInspector, refresh

    var id: Self { self }

    var group: String {
        switch self {
        case .newSession, .settings, .shortcuts: "General"
        case .addAgent, .focusNextPane, .focusPreviousPane, .stopSession: "Agents"
        case .nextTab, .previousTab, .closeTab, .tabByNumber: "Sessions"
        case .toggleSidebar, .toggleInspector, .refresh: "View"
        }
    }

    var title: String {
        switch self {
        case .newSession: "New session"
        case .settings: "Settings"
        case .shortcuts: "Keyboard shortcuts"
        case .addAgent: "Add an agent to this session"
        case .focusNextPane: "Focus next agent"
        case .focusPreviousPane: "Focus previous agent"
        case .stopSession: "Stop session"
        case .nextTab: "Next session tab"
        case .previousTab: "Previous session tab"
        case .closeTab: "Close session tab"
        case .tabByNumber: "Jump to session tab 1–9"
        case .toggleSidebar: "Show/hide sidebar"
        case .toggleInspector: "Show/hide changes"
        case .refresh: "Refresh"
        }
    }

    var keys: String {
        switch self {
        case .newSession: "⌘N"
        case .settings: "⌘,"
        case .shortcuts: "⌘/"
        case .addAgent: "⌘T"
        case .focusNextPane: "⌥⌘→"
        case .focusPreviousPane: "⌥⌘←"
        case .stopSession: "⌘."
        case .nextTab: "⇧⌘]"
        case .previousTab: "⇧⌘["
        case .closeTab: "⌘W"
        case .tabByNumber: "⌘1 … ⌘9"
        case .toggleSidebar: "⌃⌘S"
        case .toggleInspector: "⌥⌘I"
        case .refresh: "⌘R"
        }
    }
}

struct ShortcutsSheet: View {
    @Environment(AppModel.self) private var model

    var body: some View {
        let groups = ["General", "Sessions", "Agents", "View"]
        SheetChrome(title: "Keyboard shortcuts", symbol: "keyboard") {
            VStack(alignment: .leading, spacing: 14) {
                ForEach(groups, id: \.self) { group in
                    VStack(alignment: .leading, spacing: 6) {
                        Text(group).font(Theme.caption.weight(.semibold)).foregroundStyle(Theme.subtle)
                        ForEach(Shortcut.allCases.filter { $0.group == group }) { shortcut in
                            HStack {
                                Text(shortcut.title)
                                Spacer()
                                Text(shortcut.keys)
                                    .font(.system(size: 12, weight: .medium, design: .rounded))
                                    .foregroundStyle(Theme.muted)
                                    .padding(.horizontal, 7).padding(.vertical, 2)
                                    .background(RoundedRectangle(cornerRadius: 5).fill(Theme.pill))
                                    .overlay(RoundedRectangle(cornerRadius: 5).strokeBorder(Theme.pillBorder))
                            }
                        }
                    }
                }
            }
        } footer: {
            Spacer()
            Button("Done") { model.closeSheets() }
                .buttonStyle(.primaryAction)
                .keyboardShortcut(.defaultAction)
        }
        .frame(width: 420)
    }
}

struct AppCommands: Commands {
    let model: AppModel

    var body: some Commands {
        CommandGroup(replacing: .newItem) {
            Button("New Session") { model.startNewSession() }
                .keyboardShortcut("n")
            Button("Close Session Tab") { model.closeSelectedTab() }
                .keyboardShortcut("w")
        }
        CommandMenu("Session") {
            Button("Add Agent…") {
                if case .session(let id) = model.selection, model.session(id)?.isActive == true,
                   let profile = model.connectedProfiles.first(where: { candidate in
                       !(model.panes[id] ?? []).contains { $0.profileId == candidate.id }
                   }) ?? model.connectedProfiles.first {
                    Task { await model.addAgent(sessionId: id, profileId: profile.id) }
                }
            }
            .keyboardShortcut("t")
            Button("Focus Next Agent") { model.focusPane(offset: 1) }
                .keyboardShortcut(.rightArrow, modifiers: [.command, .option])
            Button("Focus Previous Agent") { model.focusPane(offset: -1) }
                .keyboardShortcut(.leftArrow, modifiers: [.command, .option])
            Divider()
            Button("Next Tab") { model.cycleTab(1) }
                .keyboardShortcut("]", modifiers: [.command, .shift])
            Button("Previous Tab") { model.cycleTab(-1) }
                .keyboardShortcut("[", modifiers: [.command, .shift])
            ForEach(1...9, id: \.self) { number in
                Button("Tab \(number)") { model.selectTab(number - 1) }
                    .keyboardShortcut(KeyEquivalent(Character(String(number))), modifiers: .command)
            }
            Divider()
            Button("Stop Session…") { model.stopSelectedSession() }
                .keyboardShortcut(".")
        }
        CommandGroup(after: .toolbar) {
            Button("Refresh") { Task { await model.refresh() } }
                .keyboardShortcut("r")
            Button(model.showsSidebar ? "Hide Sidebar" : "Show Sidebar") { model.showsSidebar.toggle() }
                .keyboardShortcut("s", modifiers: [.control, .command])
            Button(model.showsInspector ? "Hide Changes" : "Show Changes") { model.showsInspector.toggle() }
                .keyboardShortcut("i", modifiers: [.option, .command])
        }
        CommandGroup(replacing: .help) {
            Button("Keyboard Shortcuts") { model.sheet = .shortcuts }
                .keyboardShortcut("/")
        }
    }
}
