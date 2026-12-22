import AppKit
import SwiftUI
import Testing
@testable import Meridian

/// Draws `image` at 32×32 pixels and counts the painted pixels of Antigravity's colours.
private func colours(_ image: NSImage) -> (painted: Int, warm: Int, blue: Int) {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 32, pixelsHigh: 32, bitsPerSample: 8,
                               samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                               bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    image.draw(in: NSRect(x: 0, y: 0, width: 32, height: 32))
    NSGraphicsContext.restoreGraphicsState()
    var result = (painted: 0, warm: 0, blue: 0)
    for y in 0..<32 {
        for x in 0..<32 {
            let colour = rep.colorAt(x: x, y: y)!.usingColorSpace(.sRGB)!
            guard colour.alphaComponent > 0.1 else { continue }
            result.painted += 1
            // The mark's red and orange crown, and its #3186FF blue body.
            if colour.redComponent > 0.8 && colour.blueComponent < 0.5 { result.warm += 1 }
            if colour.blueComponent > 0.8 && colour.redComponent < 0.4 { result.blue += 1 }
        }
    }
    return result
}

@Test(arguments: ["claude", "codex", "agy", "opencode"])
func everyAgentHasItsOwnArtwork(provider: String) throws {
    let image = try #require(AgentIcon.artwork(provider))
    #expect(image.size == NSSize(width: 16, height: 16))
    for other in ["claude", "codex", "agy", "opencode"] where other != provider {
        #expect(image.tiffRepresentation != AgentIcon.artwork(other)?.tiffRepresentation)
    }
}

@Test func antigravityShowsItsFullColourLogo() throws {
    #expect(AgentIcon.assetName("agy") == "Antigravity")
    let logo = try #require(AgentIcon.artwork("agy"))
    // macOS uses 1x and 2x; both ship so menus and tabs stay sharp on any display.
    #expect(Set(logo.representations.map(\.pixelsWide)).isSuperset(of: [16, 32]))
    // Drawn at 32 px, the committed logo paints about 365 pixels: some 20 warm and 200 blue.
    let found = colours(logo)
    #expect(found.painted > 300 && found.warm >= 15 && found.blue >= 150)
    // Claude's mark is orange only; a mix of both colours is Antigravity's.
    #expect(colours(try #require(AgentIcon.artwork("claude"))).blue == 0)
}

/// What the menu held while open. The timer that reads it fires on the main run loop while the menu tracks,
/// so nothing crosses threads.
private final class SeenItems: @unchecked Sendable { var items: [NSMenuItem] = [] }

/// The items of the first menu in `view`, read while it is open for half a second. SwiftUI fills a menu only
/// while it is open, so this shows it on screen briefly; the tests using it run only with MERIDIAN_UI_TESTS=1.
@MainActor
private func openMenuItems<Content: View>(_ view: Content) throws -> [NSMenuItem] {
    _ = NSApplication.shared
    let host = NSHostingView(rootView: view)
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 400, height: 60), styleMask: [.borderless],
                          backing: .buffered, defer: false)
    window.isReleasedWhenClosed = false  // ARC owns it; closing must not release it a second time.
    window.contentView = host
    host.layoutSubtreeIfNeeded()
    RunLoop.main.run(until: Date().addingTimeInterval(0.3))
    func popup(in view: NSView) -> NSPopUpButton? {
        view as? NSPopUpButton ?? view.subviews.lazy.compactMap(popup).first
    }
    let button = try #require(popup(in: host))
    let menu = try #require(button.menu)
    let seen = SeenItems()
    nonisolated(unsafe) let open = menu
    let timer = Timer(timeInterval: 0.5, repeats: false) { _ in
        seen.items = open.items
        open.cancelTracking()
    }
    RunLoop.main.add(timer, forMode: .common)
    window.orderFrontRegardless()
    button.performClick(nil)
    window.close()
    for item in seen.items {
        let image = item.image.map { "\($0.size) template: \($0.isTemplate) colours: \(colours($0))" } ?? "none"
        print("menu item \"\(item.title)\" image:", image)
    }
    return seen.items
}

private let uiTests = ProcessInfo.processInfo.environment["MERIDIAN_UI_TESTS"] == "1"

@MainActor @Test(.enabled(if: uiTests))
func plusMenuShowsAntigravitysLogo() throws {
    let items = try openMenuItems(WorkstreamTerminalBar(terminals: [], selectedID: "", switching: false, canAdd: true,
                                                        select: { _ in }, add: { _ in }, close: { _ in },
                                                        handOff: { _, _ in }))
    #expect(items.map(\.title).contains("Claude"))
    #expect(items.first { $0.title == "OpenCode" }?.image != nil)
    let image = try #require(items.first { $0.title == "Antigravity" }?.image)
    #expect(image.size == NSSize(width: 16, height: 16))
    #expect(!image.isTemplate)
    let found = colours(image)
    #expect(found.painted > 300 && found.warm >= 15 && found.blue >= 150)
}

/// The icon Antigravity's menu item had before its logo (5370908's AgentIcon), rebuilt in a menu of its own.
@MainActor @Test(.enabled(if: uiTests))
func theEarlierPlaceholderAlsoReachedTheMenu() throws {
    let items = try openMenuItems(Menu {
        Button {} label: {
            Label { Text("Antigravity") } icon: {
                Image(systemName: "a.circle").frame(width: 16, height: 16).accessibilityHidden(true)
            }
        }
    } label: { Image(systemName: "plus") }.menuStyle(.borderlessButton).fixedSize())
    // A monochrome symbol drawn in the menu's text colour: present, but none of the logo's colours.
    let image = try #require(items.first { $0.title == "Antigravity" }?.image)
    #expect(image.isTemplate)
    #expect(colours(image).painted > 0 && colours(image).warm == 0)
}

@MainActor @Test(.enabled(if: uiTests))
func openCodeSelectionSurvivesQuestionToggle() throws {
    _ = NSApplication.shared
    let suite = UUID().uuidString
    let defaults = try #require(UserDefaults(suiteName: suite))
    defer { defaults.removePersistentDomain(forName: suite) }
    defaults.set("claude", forKey: "newStreamProvider")
    let sheet = NewStream(store: Store(), folder: "/tmp", recentFolders: ["/tmp", "/a", "/b", "/c"], created: { _, _, _ in })
        .defaultAppStorage(defaults)
    let host = NSHostingView(rootView: sheet)
    let window = NSWindow(contentRect: NSRect(origin: .zero, size: host.fittingSize), styleMask: [.borderless],
                          backing: .buffered, defer: false)
    window.isReleasedWhenClosed = false
    window.contentView = host
    window.orderFrontRegardless()
    defer { window.close() }
    func control<T: NSView>(_ type: T.Type, in view: NSView) -> T? {
        view as? T ?? view.subviews.lazy.compactMap { control(type, in: $0) }.first
    }
    func selection() throws -> (String?, NSRect, NSRect) {
        RunLoop.main.run(until: Date().addingTimeInterval(0.3))
        window.setContentSize(host.fittingSize)
        host.layoutSubtreeIfNeeded()
        let picker = try #require(control(NSSegmentedControl.self, in: host))
        let field = try #require(control(NSTextField.self, in: host))
        let frame = picker.convert(picker.bounds, to: host)
        let folder = field.convert(field.bounds, to: host)
        let labels = (0..<picker.segmentCount).compactMap { picker.label(forSegment: $0) }
        print("New workstream picker", labels, picker.selectedSegment, "frame", frame, "field", folder)
        return (labels.indices.contains(picker.selectedSegment) ? labels[picker.selectedSegment] : nil, frame, folder)
    }
    let initial = try selection()
    #expect(initial.0 == "Claude Code")
    for (index, label) in [(2, "OpenCode"), (3, "Antigravity"), (1, "Codex CLI"), (2, "OpenCode")] {
        let picker = try #require(control(NSSegmentedControl.self, in: host))
        picker.selectedSegment = index
        picker.sendAction(picker.action, to: picker.target)
        let current = try selection()
        #expect(current.0 == label)
        try #require(current.1 == initial.1 && current.2 == initial.2)
    }
    let toggle = try #require(control(NSSwitch.self, in: host))
    toggle.performClick(nil)
    let question = try selection()
    #expect(["Claude Code", "Codex CLI"].contains(question.0 ?? ""))
    // Question mode has two segments instead of four. It keeps the same top and left edges.
    #expect(question.1.origin == initial.1.origin)
    #expect(question.1.height == initial.1.height)
    #expect(try #require(control(NSSegmentedControl.self, in: host)).segmentCount == 2)
    toggle.performClick(nil)
    let restored = try selection()
    #expect(restored.0 == "OpenCode")
    #expect(restored.1 == initial.1 && restored.2 == initial.2)
}
