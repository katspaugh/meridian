import AppKit
import Foundation
import SwiftUI
import Testing
@testable import Meridian

private func terminal(_ id: String, provider: String = "claude") -> WorkstreamTerminal {
    WorkstreamTerminal(id: id, title: id, provider: provider, state: "Working", detail: "",
                       session: nil, terminalSocket: nil, live: true, nativeView: false, agents: [])
}

private func keyEvent(
    type: NSEvent.EventType = .keyDown,
    keyCode: UInt16,
    modifiers: NSEvent.ModifierFlags,
    characters: String,
    ignoringModifiers: String,
    windowNumber: Int = 0
) throws -> NSEvent {
    try #require(NSEvent.keyEvent(
        with: type,
        location: .zero,
        modifierFlags: modifiers,
        timestamp: 1,
        windowNumber: windowNumber,
        context: nil,
        characters: characters,
        charactersIgnoringModifiers: ignoringModifiers,
        isARepeat: false,
        keyCode: keyCode
    ))
}

@Test func adjacentTerminalCyclesAndWrapsInBothDirections() {
    let tabs = [terminal("a"), terminal("b"), terminal("c")]

    #expect(WorkstreamTerminalBar.adjacentTerminal(in: tabs, selectedID: "a", direction: .next)?.id == "b")
    #expect(WorkstreamTerminalBar.adjacentTerminal(in: tabs, selectedID: "b", direction: .next)?.id == "c")
    #expect(WorkstreamTerminalBar.adjacentTerminal(in: tabs, selectedID: "c", direction: .next)?.id == "a")

    #expect(WorkstreamTerminalBar.adjacentTerminal(in: tabs, selectedID: "a", direction: .previous)?.id == "c")
    #expect(WorkstreamTerminalBar.adjacentTerminal(in: tabs, selectedID: "c", direction: .previous)?.id == "b")
    #expect(WorkstreamTerminalBar.adjacentTerminal(in: tabs, selectedID: "b", direction: .previous)?.id == "a")
}

@Test func adjacentTerminalHandlesSingleEmptyAndUnknownSelection() {
    #expect(WorkstreamTerminalBar.adjacentTerminal(in: [], selectedID: nil, direction: .next) == nil)
    #expect(WorkstreamTerminalBar.adjacentTerminal(in: [terminal("only")], selectedID: "only", direction: .next) == nil)
    #expect(WorkstreamTerminalBar.adjacentTerminal(in: [terminal("only")], selectedID: "only", direction: .previous) == nil)

    let tabs = [terminal("a"), terminal("b"), terminal("c")]
    #expect(WorkstreamTerminalBar.adjacentTerminal(in: tabs, selectedID: nil, direction: .next)?.id == "b")
    #expect(WorkstreamTerminalBar.adjacentTerminal(in: tabs, selectedID: "missing", direction: .previous)?.id == "c")
}

@Test func shortcutMatchesCtrlTabAndCtrlShiftTabOnly() throws {
    let ctrlTab = try keyEvent(keyCode: 48, modifiers: .control, characters: "\t", ignoringModifiers: "\t")
    #expect(TerminalTabDirection.from(ctrlTab) == .next)

    let ctrlShiftBacktab = try keyEvent(keyCode: 48, modifiers: [.control, .shift], characters: "\u{19}", ignoringModifiers: "\u{19}")
    #expect(TerminalTabDirection.from(ctrlShiftBacktab) == .previous)

    let ctrlShiftTab = try keyEvent(keyCode: 48, modifiers: [.control, .shift], characters: "\t", ignoringModifiers: "\t")
    #expect(TerminalTabDirection.from(ctrlShiftTab) == .previous)

    let capsCtrlTab = try keyEvent(keyCode: 48, modifiers: [.control, .capsLock], characters: "\t", ignoringModifiers: "\t")
    #expect(TerminalTabDirection.from(capsCtrlTab) == .next)

    let plainTab = try keyEvent(keyCode: 48, modifiers: [], characters: "\t", ignoringModifiers: "\t")
    #expect(TerminalTabDirection.from(plainTab) == nil)

    let shiftTab = try keyEvent(keyCode: 48, modifiers: .shift, characters: "\u{19}", ignoringModifiers: "\u{19}")
    #expect(TerminalTabDirection.from(shiftTab) == nil)

    let cmdTab = try keyEvent(keyCode: 48, modifiers: .command, characters: "\t", ignoringModifiers: "\t")
    #expect(TerminalTabDirection.from(cmdTab) == nil)

    let ctrlOptionTab = try keyEvent(keyCode: 48, modifiers: [.control, .option], characters: "\t", ignoringModifiers: "\t")
    #expect(TerminalTabDirection.from(ctrlOptionTab) == nil)

    // Ctrl+I sends ASCII 0x09 (\t) in characters, but must stay untouched for terminal apps.
    let ctrlI = try keyEvent(keyCode: 34, modifiers: .control, characters: "\t", ignoringModifiers: "i")
    #expect(TerminalTabDirection.from(ctrlI) == nil)

    let keyUp = try keyEvent(type: .keyUp, keyCode: 48, modifiers: .control, characters: "\t", ignoringModifiers: "\t")
    #expect(TerminalTabDirection.from(keyUp) == nil)
}

@Test @MainActor func windowKeyMonitorConsumesOnlyOwnWindowEvents() throws {
    _ = NSApplication.shared
    let mainWindow = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 300, height: 200),
                              styleMask: [.titled], backing: .buffered, defer: false)
    let otherWindow = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 300, height: 200),
                               styleMask: [.titled], backing: .buffered, defer: false)
    let hostView = NSView()
    mainWindow.contentView = hostView

    var handled: [TerminalTabDirection] = []
    var allowSwitch = true
    let coordinator = WorkstreamTabKeyMonitor.Coordinator { direction in
        guard allowSwitch else { return false }
        handled.append(direction)
        return true
    }
    coordinator.attach(to: hostView)
    defer { coordinator.stop() }

    let nextEvent = try keyEvent(keyCode: 48, modifiers: .control, characters: "\t", ignoringModifiers: "\t",
                                 windowNumber: mainWindow.windowNumber)
    #expect(coordinator.process(nextEvent) == nil)
    #expect(handled == [.next])

    let prevEvent = try keyEvent(keyCode: 48, modifiers: [.control, .shift], characters: "\u{19}", ignoringModifiers: "\u{19}",
                                 windowNumber: mainWindow.windowNumber)
    #expect(coordinator.process(prevEvent) == nil)
    #expect(handled == [.next, .previous])

    let otherEvent = try keyEvent(keyCode: 48, modifiers: .control, characters: "\t", ignoringModifiers: "\t",
                                  windowNumber: otherWindow.windowNumber)
    #expect(coordinator.process(otherEvent) === otherEvent)
    #expect(handled == [.next, .previous])

    let ctrlI = try keyEvent(keyCode: 34, modifiers: .control, characters: "\t", ignoringModifiers: "i",
                             windowNumber: mainWindow.windowNumber)
    #expect(coordinator.process(ctrlI) === ctrlI)

    allowSwitch = false
    #expect(coordinator.process(nextEvent) === nextEvent)
    #expect(handled == [.next, .previous])
}

@Test @MainActor func localMonitorInterceptsRealAppKitKeyEventAndIgnoresSheet() throws {
    let app = NSApplication.shared
    let mainWindow = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 300, height: 200),
                              styleMask: [.titled], backing: .buffered, defer: false)
    let hostView = NSView()
    mainWindow.contentView = hostView

    var handled: [TerminalTabDirection] = []
    let coordinator = WorkstreamTabKeyMonitor.Coordinator { direction in
        handled.append(direction)
        return true
    }
    coordinator.attach(to: hostView)
    defer { coordinator.stop() }

    let nextEvent = try keyEvent(keyCode: 48, modifiers: .control, characters: "\t", ignoringModifiers: "\t",
                                 windowNumber: mainWindow.windowNumber)
    app.sendEvent(nextEvent)
    #expect(handled == [.next])

    let prevEvent = try keyEvent(keyCode: 48, modifiers: [.control, .shift], characters: "\u{19}", ignoringModifiers: "\u{19}",
                                 windowNumber: mainWindow.windowNumber)
    app.sendEvent(prevEvent)
    #expect(handled == [.next, .previous])

    let sheet = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 120, height: 80),
                         styleMask: [.titled], backing: .buffered, defer: false)
    mainWindow.beginSheet(sheet)
    defer { mainWindow.endSheet(sheet) }
    #expect(mainWindow.attachedSheet === sheet)
    #expect(coordinator.process(nextEvent) === nextEvent)
    #expect(handled == [.next, .previous])
}

@MainActor
private final class RecordingResponderView: NSView {
    var keyDowns: [NSEvent] = []
    var keyEquivalents: [NSEvent] = []
    override var acceptsFirstResponder: Bool { true }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        keyEquivalents.append(event)
        return false
    }

    override func keyDown(with event: NSEvent) {
        keyDowns.append(event)
    }
}

@Test @MainActor func localMonitorConsumesHandledShortcutsBeforeDownstreamResponder() throws {
    let app = NSApplication.shared
    let window = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: 300, height: 200),
                          styleMask: [.titled], backing: .buffered, defer: false)
    let responder = RecordingResponderView(frame: NSRect(x: 0, y: 0, width: 300, height: 200))
    window.contentView = responder
    window.makeKeyAndOrderFront(nil)
    defer { window.orderOut(nil) }
    #expect(window.makeFirstResponder(responder))

    var handled: [TerminalTabDirection] = []
    var allowSwitch = true
    let coordinator = WorkstreamTabKeyMonitor.Coordinator { direction in
        guard allowSwitch else { return false }
        handled.append(direction)
        return true
    }
    coordinator.attach(to: responder)
    defer { coordinator.stop() }

    let nextEvent = try keyEvent(keyCode: 48, modifiers: .control, characters: "\t", ignoringModifiers: "\t",
                                 windowNumber: window.windowNumber)
    app.sendEvent(nextEvent)
    #expect(handled == [.next])
    #expect(responder.keyDowns.isEmpty)
    #expect(responder.keyEquivalents.isEmpty)

    let prevEvent = try keyEvent(keyCode: 48, modifiers: [.control, .shift], characters: "\u{19}", ignoringModifiers: "\u{19}",
                                 windowNumber: window.windowNumber)
    app.sendEvent(prevEvent)
    #expect(handled == [.next, .previous])
    #expect(responder.keyDowns.isEmpty)
    #expect(responder.keyEquivalents.isEmpty)

    // Unhandled keys and unconsumed Ctrl+Tab (e.g. single-tab workstream) still reach the responder.
    let ctrlI = try keyEvent(keyCode: 34, modifiers: .control, characters: "\t", ignoringModifiers: "i",
                             windowNumber: window.windowNumber)
    app.sendEvent(ctrlI)
    #expect(responder.keyDowns.count == 1)

    allowSwitch = false
    app.sendEvent(nextEvent)
    #expect(handled == [.next, .previous])
    #expect(responder.keyDowns.count + responder.keyEquivalents.count > 1)
}

@Test @MainActor func hostedWorkstreamTerminalBarCyclesSelectionOnRealAppKitKeyEvents() throws {
    let app = NSApplication.shared
    let tabs = [terminal("a"), terminal("b"), terminal("c")]
    var selectedID = "a"

    let root = WorkstreamTerminalBar(
        terminals: tabs, selectedID: selectedID, switching: false, canAdd: true,
        select: { selectedID = $0.id }, add: { _ in }, close: { _ in }, handOff: { _, _ in }
    )
    .background(WorkstreamTabKeyMonitor { direction in
        guard let next = WorkstreamTerminalBar.adjacentTerminal(in: tabs, selectedID: selectedID, direction: direction) else {
            return false
        }
        selectedID = next.id
        return true
    })

    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 400, height: 120),
                          styleMask: [.titled], backing: .buffered, defer: false)
    let hosting = NSHostingView(rootView: root)
    window.contentView = hosting
    hosting.layoutSubtreeIfNeeded()

    let nextEvent = try keyEvent(keyCode: 48, modifiers: .control, characters: "\t", ignoringModifiers: "\t",
                                 windowNumber: window.windowNumber)
    let prevEvent = try keyEvent(keyCode: 48, modifiers: [.control, .shift], characters: "\u{19}", ignoringModifiers: "\u{19}",
                                 windowNumber: window.windowNumber)

    app.sendEvent(nextEvent)
    #expect(selectedID == "b")
    app.sendEvent(nextEvent)
    #expect(selectedID == "c")
    app.sendEvent(nextEvent)
    #expect(selectedID == "a")
    app.sendEvent(prevEvent)
    #expect(selectedID == "c")

    window.contentView = nil
    app.sendEvent(nextEvent)
    #expect(selectedID == "c")
}

@Test @MainActor func handOffIsOfferedOnlyForAgentTabsInWritableWorkstreams() {
    #expect(WorkstreamTerminalBar.agents.map(\.0) == ["claude", "codex", "opencode", "agy"])
    for (provider, _) in WorkstreamTerminalBar.agents {
        #expect(WorkstreamTerminalBar.canHandOff(terminal("term-1", provider: provider), allowsAdd: true))
        #expect(!WorkstreamTerminalBar.canHandOff(terminal("term-1", provider: provider), allowsAdd: false))
    }
    #expect(!WorkstreamTerminalBar.canHandOff(terminal("term-1", provider: "shell"), allowsAdd: true))
}

/// Right-clicks the only tab of a terminal bar and gives its menu to `check`.
@MainActor private func withTabMenu(provider: String = "claude", canAdd: Bool = true, allowsAdd: Bool = true,
                                    handOff: @escaping (WorkstreamTerminal, String) -> Void = { _, _ in },
                                    check: (NSMenu) throws -> Void) throws {
    _ = NSApplication.shared
    let host = NSHostingView(rootView: WorkstreamTerminalBar(
        terminals: [terminal("a", provider: provider)], selectedID: "a", switching: false, canAdd: canAdd, allowsAdd: allowsAdd,
        select: { _ in }, add: { _ in }, close: { _ in }, handOff: handOff))
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 400, height: 40), styleMask: [.borderless],
                          backing: .buffered, defer: false)
    window.isReleasedWhenClosed = false
    window.contentView = host
    window.orderFrontRegardless()
    defer { window.close() }
    host.layoutSubtreeIfNeeded()
    RunLoop.main.run(until: Date().addingTimeInterval(0.3))
    let click = try #require(NSEvent.mouseEvent(with: .rightMouseDown, location: NSPoint(x: 30, y: 20), modifierFlags: [],
                                                timestamp: 0, windowNumber: window.windowNumber, context: nil,
                                                eventNumber: 0, clickCount: 1, pressure: 1))
    let target = try #require(host.hitTest(NSPoint(x: 30, y: 20)))
    let menu = try #require(target.menu(for: click) ?? host.menu(for: click))
    menu.delegate?.menuNeedsUpdate?(menu)
    try check(menu)
}

@Test(.enabled(if: ProcessInfo.processInfo.environment["MERIDIAN_UI_TESTS"] == "1"))
@MainActor func tabContextMenuHandsOffToTheChosenAgent() throws {
    var chosen: [String] = []
    try withTabMenu(handOff: { chosen.append($0.id + " " + $1) }) { menu in
        let item = try #require(menu.items.first { $0.title == "Hand off to…" })
        #expect(item.isEnabled)
        let submenu = try #require(item.submenu)
        submenu.delegate?.menuNeedsUpdate?(submenu)
        #expect(submenu.items.map(\.title) == ["Claude", "Codex", "OpenCode", "Antigravity"])
        #expect(submenu.items.allSatisfy { $0.image != nil })
        submenu.performActionForItem(at: 1)
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        #expect(chosen == ["a codex"])
    }
}

@Test(.enabled(if: ProcessInfo.processInfo.environment["MERIDIAN_UI_TESTS"] == "1"))
@MainActor func tabContextMenuOffersNoHandOffWhereNoTerminalCanBeAdded() throws {
    // A plain shell, and a workstream that never takes more terminals.
    try withTabMenu(provider: "shell") { #expect($0.items.map(\.title) == ["Close Terminal"]) }
    try withTabMenu(allowsAdd: false) { #expect($0.items.map(\.title) == ["Close Terminal"]) }
    // While the app is busy: shown, but no agent can be chosen.
    var chosen: [String] = []
    try withTabMenu(canAdd: false, handOff: { chosen.append($0.id + " " + $1) }) { menu in
        let submenu = try #require(menu.items.first { $0.title == "Hand off to…" }?.submenu)
        submenu.delegate?.menuNeedsUpdate?(submenu)
        submenu.update()
        #expect(submenu.items.map(\.isEnabled) == [false, false, false, false])
        for index in submenu.items.indices { submenu.performActionForItem(at: index) }
        RunLoop.main.run(until: Date().addingTimeInterval(0.1))
        #expect(chosen.isEmpty)
    }
}
