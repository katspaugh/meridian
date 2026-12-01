import SwiftUI

struct BotSidebar: View {
    @ObservedObject var store: ManagerStore
    let workingStreamIDs: Set<String>
    let selectedBot: String?
    let query: String
    let openChat: (String) -> Void
    @State private var expanded = true

    var body: some View {
        HStack {
            Button { expanded.toggle() } label: {
                HStack(spacing: 5) {
                    Image(systemName: expanded ? "chevron.down" : "chevron.right").font(.caption2.weight(.semibold))
                    Text("Bots").font(.headline)
                }
                .frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
            }
            .accessibilityLabel(expanded ? "Collapse bots" : "Expand bots")
            SettingsLink { Image(systemName: "slider.horizontal.3") }
                .help("Bot settings")
        }
        .buttonStyle(.plain)
        .foregroundStyle(.secondary)
        .onChange(of: selectedBot) { _, selected in
            if selected != nil { expanded = true }
        }
        if expanded {
            ForEach(store.state?.bots ?? []) { bot in
                if query.isEmpty || bot.name.localizedStandardContains(query) ||
                    bot.description.localizedStandardContains(query) {
                    botRow(bot)
                }
            }
        }
    }

    private func botRow(_ bot: SoulBot) -> some View {
        let working = workingStreamIDs.intersection(bot.streams).count
        let asks = store.state?.asks.filter { $0.bot == bot.id }.count ?? 0
        let activity = store.state?.events.first { $0.bot == bot.id }
        let busy = store.running.contains(bot.id)
        let active = selectedBot == bot.id
        let attention = asks > 0 || !bot.errors.isEmpty || store.failures[bot.id] != nil
        return Button { openChat(bot.id) } label: {
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 4) {
                    Text(bot.name).fontWeight(active || attention ? .semibold : .regular).lineLimit(1)
                    if attention {
                        Circle().fill(.orange).frame(width: 6, height: 6)
                            .accessibilityLabel("Needs attention")
                    }
                    Spacer(minLength: 2)
                    if busy {
                        ProgressView().controlSize(.mini)
                    } else if working > 0 {
                        Circle().trim(from: 0.1, to: 0.89)
                            .stroke(.yellow, style: StrokeStyle(lineWidth: 1.6, lineCap: .round))
                            .rotationEffect(.degrees(-90)).frame(width: 8, height: 8)
                        Text("\(working)").foregroundStyle(.secondary)
                    } else if let time = activity?.time ?? bot.lastRun {
                        Text(Date(timeIntervalSince1970: time), format: .relative(presentation: .numeric, unitsStyle: .narrow))
                            .font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                    }
                }
                Text(subtitle(bot, asks: asks, working: working, activity: activity))
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            .padding(.horizontal, 6).padding(.vertical, 5)
            .background(active ? Color.primary.opacity(0.08) : .clear, in: RoundedRectangle(cornerRadius: 9))
            .overlay(RoundedRectangle(cornerRadius: 9).strokeBorder(active ? Color.primary.opacity(0.18) : .clear))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(bot.description)
    }

    private func subtitle(_ bot: SoulBot, asks: Int, working: Int, activity: ManagerEvent?) -> String {
        if asks > 0 { return "\(asks) \(asks == 1 ? "needs" : "need") you" }
        if let error = store.failures[bot.id] ?? bot.errors.first { return error }
        if store.state?.paused == true { return "Paused" }
        if !bot.enabled { return "Watching off" }
        if store.running.contains(bot.id) { return bot.id == "manager" ? "Preparing briefing…" : "Checking for updates…" }
        if working > 0 { return "\(working) working" }
        if let activity { return activity.summary }
        switch bot.id {
        case "scout": return "GitHub and Linear"
        case "reviews": return "Pull request reviews"
        default: return "Workstream coordination"
        }
    }
}
