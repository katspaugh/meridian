import SwiftUI

struct AgentIcon: View {
    let provider: String

    /// The asset catalog image that marks an agent's terminals and menu items.
    static func assetName(_ provider: String) -> String {
        ["codex": "Codex", "agy": "Antigravity", "opencode": "OpenCode"][provider] ?? "Claude"
    }

    static func artwork(_ provider: String) -> NSImage? {
        Bundle.module.image(forResource: assetName(provider))
    }

    var body: some View {
        if provider == "shell" {
            Image(systemName: "terminal").frame(width: 16, height: 16).accessibilityHidden(true)
        } else {
        // Antigravity's mark: Google's full-colour press SVG (antigravity.google/press), framed to
        // viewBox 20 20 140 140 and rendered to 16 and 32 px bitmaps.
        Image(Self.assetName(provider), bundle: .module)
            .resizable()
            .scaledToFit()
            .frame(width: 16, height: 16)
            .foregroundStyle(.primary)
            .accessibilityHidden(true)
        }
    }
}
