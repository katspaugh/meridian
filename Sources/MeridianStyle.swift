import SwiftUI

/// A small uppercase label that heads a sidebar or panel section.
struct SectionLabel: View {
    let title: String
    var count: Int? = nil

    init(_ title: String, count: Int? = nil) {
        self.title = title
        self.count = count
    }

    var body: some View {
        HStack(spacing: 8) {
            Text(title.uppercased())
                .font(.system(size: 11, weight: .medium))
                .tracking(0.6)
                .foregroundStyle(.secondary)
            if let count {
                Text("\(count)").font(.system(size: 11)).monospacedDigit().foregroundStyle(.tertiary)
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }
}

struct StatusDot: View {
    let color: Color
    var size: CGFloat = 7

    var body: some View {
        Circle().fill(color).frame(width: size, height: size).accessibilityHidden(true)
    }
}

/// A quiet rounded card: a faint fill with a hairline border.
struct CardBackground: ViewModifier {
    var radius: CGFloat = 9

    func body(content: Content) -> some View {
        content
            .background(Color.primary.opacity(0.035), in: RoundedRectangle(cornerRadius: radius))
            .overlay(RoundedRectangle(cornerRadius: radius).strokeBorder(Color.primary.opacity(0.08)))
    }
}

extension View {
    func card(radius: CGFloat = 9) -> some View { modifier(CardBackground(radius: radius)) }
}

/// A thin capsule meter, used for task progress and account usage.
struct ThinMeter: View {
    let fraction: Double
    var color: Color = .accentColor
    var width: CGFloat? = nil

    var body: some View {
        let value = min(1, max(0, fraction))
        Capsule().fill(Color.primary.opacity(0.1))
            .overlay(alignment: .leading) {
                GeometryReader { proxy in
                    Capsule().fill(color).frame(width: proxy.size.width * value)
                }
            }
            .frame(width: width, height: 4)
            .accessibilityHidden(true)
    }
}

extension WorkstreamCue {
    /// The short status shown under a workstream in the sidebar.
    var label: String {
        switch self {
        case .input: return "Needs input"
        case .blocked: return "Blocked"
        case .complete: return "Ready to complete"
        }
    }

    var statusColor: Color {
        switch self {
        case .input: return .orange
        case .blocked: return .red
        case .complete: return .green
        }
    }
}

extension Stream {
    /// The status line for a workstream without a pending cue.
    var stateLabel: String {
        switch displayState {
        case "Needs you": return "Needs input"
        case "Review": return isQuestion ? "Answered" : "Ready for review"
        case "Working": return "Working"
        case "Done": return "Completed"
        case "Ready": return "Idle"
        default: return displayState
        }
    }

    /// An agent at its prompt with nothing to do or review. Offline and queued streams stay visible.
    func isIdle(pulls: [String: PullRequest]) -> Bool {
        displayState == "Ready" && nextCue(pulls: pulls) == nil
            && !agents.contains { $0.state == "Working" || $0.state == "Needs you" }
    }

    var agentNames: String {
        sidebarProviders.map { provider in
            switch provider {
            case "codex": return "Codex"
            case "claude": return "Claude"
            case "agy": return "Antigravity"
            case "opencode": return "OpenCode"
            default: return "Terminal"
            }
        }.joined(separator: " + ")
    }

    var projectName: String { URL(fileURLWithPath: projectPath).lastPathComponent }
}

/// The window header's buttons: a hairline outline, or a light filled button for the main action.
struct HeaderButtonStyle: ButtonStyle {
    var prominent = false

    func makeBody(configuration: Configuration) -> some View {
        HeaderButton(configuration: configuration, prominent: prominent)
    }

    private struct HeaderButton: View {
        let configuration: ButtonStyleConfiguration
        let prominent: Bool
        @Environment(\.isEnabled) private var isEnabled
        @State private var hovering = false

        var body: some View {
            let shape = RoundedRectangle(cornerRadius: 6)
            configuration.label
                .font(.system(size: 12, weight: prominent ? .medium : .regular))
                .lineLimit(1)
                .padding(.horizontal, prominent ? 12 : 10)
                .frame(height: 28)
                .foregroundStyle(prominent ? Color(nsColor: .windowBackgroundColor) : Color.primary.opacity(0.85))
                .background {
                    if prominent {
                        shape.fill(Color.primary.opacity(configuration.isPressed ? 0.75 : hovering ? 1 : 0.9))
                    } else {
                        shape.fill(Color.primary.opacity(configuration.isPressed ? 0.1 : hovering ? 0.05 : 0))
                    }
                }
                .overlay { if !prominent { shape.strokeBorder(Color.primary.opacity(0.12)) } }
                .contentShape(shape)
                .opacity(isEnabled ? 1 : 0.45)
                .onHover { hovering = $0 }
        }
    }
}
