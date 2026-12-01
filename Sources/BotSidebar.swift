import SwiftUI

struct BotSidebar: View {
    @ObservedObject var store: ManagerStore
    let streams: [Stream]
    let selectedBot: String?
    let selectedStream: String?
    @Binding var expandedBot: String?
    let query: String
    let openChat: (String) -> Void
    let openStream: (Stream) -> Void
    @State private var expanded = true
    @State private var showingAll: Set<String> = []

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
            if let selected { expanded = true; expandedBot = selected }
        }
        if expanded {
            ForEach(store.state?.bots ?? []) { bot in
                if query.isEmpty || bot.name.localizedStandardContains(query) ||
                    bot.description.localizedStandardContains(query) {
                    let streamIDs = Set(bot.streams)
                    branch(bot, related: streams.filter { streamIDs.contains($0.id) })
                }
            }
        }
    }

    @ViewBuilder private func branch(_ bot: SoulBot, related: [Stream]) -> some View {
        let working = related.filter { $0.displayState == "Working" }.count
        let asks = store.state?.asks.filter { $0.bot == bot.id }.count ?? 0
        let activity = store.state?.events.first { $0.bot == bot.id }
        let busy = store.running.contains(bot.id)
        let active = selectedBot == bot.id
        let attention = asks > 0 || !bot.errors.isEmpty || store.failures[bot.id] != nil
        Button {
            if active && expandedBot == bot.id { expandedBot = nil } else {
                expandedBot = bot.id
                openChat(bot.id)
            }
        } label: {
            HStack(spacing: 8) {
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
                Image(systemName: expandedBot == bot.id ? "chevron.down" : "chevron.right")
                    .font(.caption2).foregroundStyle(.tertiary)
            }
            .padding(.horizontal, 6).padding(.vertical, 5)
            .background(active ? Color.primary.opacity(0.08) : .clear, in: RoundedRectangle(cornerRadius: 9))
            .overlay(RoundedRectangle(cornerRadius: 9).strokeBorder(active ? Color.primary.opacity(0.18) : .clear))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(bot.description)
        if expandedBot == bot.id {
            Button { openChat(bot.id) } label: {
                HStack(spacing: 6) {
                    Image(systemName: "house").font(.caption).foregroundStyle(.secondary)
                    Text("Home Chat")
                }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
            }
            .buttonStyle(.plain).padding(.leading, 14)
            let limit = showingAll.contains(bot.id) ? related.count : 3
            ForEach(related.prefix(limit)) { stream in
                Button { openStream(stream) } label: {
                    HStack(spacing: 5) {
                        Circle().fill(stateColor(stream.displayState)).frame(width: 6, height: 6)
                        AgentIcon(provider: stream.provider)
                        Text(stream.title).font(.callout).lineLimit(1)
                        Spacer(minLength: 0)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain).padding(.leading, 25)
                .help(stream.title + " · " + stream.displayState)
                .listRowBackground(selectedStream == stream.id ? Color.accentColor.opacity(0.16) : .clear)
            }
            if related.count > 3 {
                Button(showingAll.contains(bot.id) ? "Show fewer" : "Show all \(related.count) workstreams") {
                    if !showingAll.insert(bot.id).inserted { showingAll.remove(bot.id) }
                }
                .buttonStyle(.plain).font(.caption).foregroundStyle(.secondary).padding(.leading, 25)
            }
        }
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
