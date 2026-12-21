# Agent icons

The SVGs in `Sources/AgentIcons.xcassets` are official brand artwork, downloaded November 9, 2026:

- Claude: https://claude.com/icon.svg — original sunburst geometry and color.
- Codex: OpenAI Blossom SVG from https://developers.openai.com/codex (header). OpenAI also uses the Blossom as the Codex app icon on https://chatgpt.com/codex/. The SVG's `1em` dimensions are normalized to 16 points and `currentColor` to black; geometry is unchanged. It renders as a template for light/dark appearance.

Antigravity's mark is Google's full-colour press-kit SVG, downloaded December 15, 2026 from https://antigravity.google/assets/image/brand/antigravity-icon__full-color.svg (linked from https://antigravity.google/press). The unchanged file is `Assets/AgentIcons/antigravity-icon__full-color.svg`. It draws with masks and blur filters, so `scripts/render_antigravity_icon.sh` renders it in headless Chrome, framed to view box `20 20 140 140`, to the 16 and 32 pixel PNGs in `Sources/AgentIcons.xcassets/Antigravity.imageset`. They show in full colour, not as a template.

OpenCode’s template icon uses the paths from its [official light logo](https://opencode.ai/brand/files/opencode-logo-light.svg), centered at 16 points with a translucent inner shade. OpenCode and its mark belong to Anomaly.

Claude and its mark belong to Anthropic. Codex and the OpenAI Blossom belong to OpenAI. Antigravity and its mark belong to Google. These assets identify the corresponding agents, and are not covered by this repository's MIT license. OpenAI's brand guidelines: https://openai.com/brand/.

Both SVGs use a 16-point intrinsic width and height while retaining their original view boxes and path geometry. Native macOS menus use the asset’s intrinsic size rather than the SwiftUI image frame; keep these dimensions at 16 to avoid oversized menu items.
