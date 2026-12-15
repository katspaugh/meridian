import AppKit
import Testing
@testable import Meridian

@Test(arguments: ["claude", "codex", "agy"])
func everyAgentHasItsOwnArtwork(provider: String) throws {
    let image = try #require(AgentIcon.artwork(provider))
    #expect(image.size.width > 0 && image.size.height > 0)
}

@Test func antigravityUsesItsLogoNotClaudes() throws {
    #expect(AgentIcon.assetName("agy") == "Antigravity")
    let logo = try #require(AgentIcon.artwork("agy"))
    // macOS uses 1x and 2x; both ship so menus and tabs stay sharp on any display.
    let widths = Set(logo.representations.map(\.pixelsWide))
    #expect(widths.isSuperset(of: [16, 32]))
}
