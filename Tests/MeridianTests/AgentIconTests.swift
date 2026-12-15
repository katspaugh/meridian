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

@Test(arguments: ["claude", "codex", "agy"])
func everyAgentHasItsOwnArtwork(provider: String) throws {
    let image = try #require(AgentIcon.artwork(provider))
    #expect(image.size == NSSize(width: 16, height: 16))
    for other in ["claude", "codex", "agy"] where other != provider {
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

/// Opens the real + menu for half a second, so it runs only with MERIDIAN_UI_TESTS=1.
@MainActor @Test(.enabled(if: ProcessInfo.processInfo.environment["MERIDIAN_UI_TESTS"] == "1"))
func plusMenuShowsAntigravitysLogo() throws {
    _ = NSApplication.shared
    let host = NSHostingView(rootView: WorkstreamTerminalBar(terminals: [], selectedID: "", switching: false,
                                                             canAdd: true, select: { _ in }, add: { _ in },
                                                             close: { _ in }))
    let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 400, height: 60), styleMask: [.borderless],
                          backing: .buffered, defer: false)
    window.contentView = host
    host.layoutSubtreeIfNeeded()
    RunLoop.main.run(until: Date().addingTimeInterval(0.3))
    func popup(in view: NSView) -> NSPopUpButton? {
        view as? NSPopUpButton ?? view.subviews.lazy.compactMap(popup).first
    }
    let button = try #require(popup(in: host))
    let menu = try #require(button.menu)
    // SwiftUI fills the menu only while it is open.
    // The timer fires on the main run loop while the menu tracks, so nothing here crosses threads.
    final class Seen: @unchecked Sendable { var items: [NSMenuItem] = [] }
    let seen = Seen()
    nonisolated(unsafe) let open = menu
    let timer = Timer(timeInterval: 0.5, repeats: false) { _ in
        seen.items = open.items
        open.cancelTracking()
    }
    RunLoop.main.add(timer, forMode: .common)
    window.orderFrontRegardless()
    button.performClick(nil)
    window.close()
    let items = seen.items
    #expect(items.map(\.title).contains("Claude"))
    let item = try #require(items.first { $0.title == "Antigravity" })
    let image = try #require(item.image)
    #expect(image.size == NSSize(width: 16, height: 16))
    #expect(!image.isTemplate)
    let found = colours(image)
    print("Antigravity menu item image:", image.size, "template:", image.isTemplate, "colours:", found)
    #expect(found.painted > 300 && found.warm >= 15 && found.blue >= 150)
}
