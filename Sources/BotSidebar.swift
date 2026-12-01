import SwiftUI

struct BotSidebar: View {
    @ObservedObject var store: ManagerStore
    let workingStreamIDs: Set<String>
    let selectedBot: String?
    let query: String
    let openChat: (String) -> Void
    @State private var expanded = true
    @State private var addingBot = false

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
            Button { addingBot = true } label: { Image(systemName: "plus") }
                .accessibilityLabel("Add bot").help("Add bot")
                .sheet(isPresented: $addingBot) {
                    BotPromptEditor { profile in
                        expanded = true
                        openChat(profile.id)
                        Task { await store.refresh() }
                    }
                }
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
        let question = store.state?.asks.last { $0.bot == bot.id && !$0.summary.isEmpty }
        let event = store.state?.events.first {
            $0.bot == bot.id && !$0.summary.isEmpty && $0.trigger != "button" && $0.verdict != "unavailable"
        }
        let message = bot.id == "manager" ? store.state?.messages.first { !$0.text.isEmpty } : nil
        let updates: [(time: Double, summary: String)?] = [
            event.map { ($0.time, $0.summary) },
            question.map { ($0.time, $0.summary) },
            message.map { ($0.time, $0.text) }
        ]
        let recent = updates.compactMap { $0 }.max { $0.time < $1.time }
        let busy = store.running.contains(bot.id)
        let active = selectedBot == bot.id
        let error = store.failures[bot.id] ?? bot.errors.first
        let attention = question != nil || error != nil
        let detail = recent?.summary ?? error ?? fallbackSubtitle(bot, busy: busy)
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
                    } else if let time = recent?.time ?? bot.lastRun {
                        Text(Date(timeIntervalSince1970: time), format: .relative(presentation: .numeric, unitsStyle: .narrow))
                            .font(.caption2).foregroundStyle(.secondary).lineLimit(1)
                    }
                }
                Text(detail)
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            .padding(.horizontal, 6).padding(.vertical, 5)
            .background(active ? Color.primary.opacity(0.08) : .clear, in: RoundedRectangle(cornerRadius: 9))
            .overlay(RoundedRectangle(cornerRadius: 9).strokeBorder(active ? Color.primary.opacity(0.18) : .clear))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help(error.map { $0 == detail ? detail : detail + "\n" + $0 } ?? detail)
    }

    private func fallbackSubtitle(_ bot: SoulBot, busy: Bool) -> String {
        if !bot.hasWorker { return "Home Chat" }
        if store.state?.paused == true { return "Paused" }
        if !bot.enabled { return "Watching off" }
        switch bot.id {
        case "scout": return busy ? "Checking GitHub and Linear…" : "GitHub and Linear feedback"
        case "reviews": return busy ? "Checking PR review requests…" : "Pull request reviews"
        default: return busy ? "Preparing the workstream briefing…" : "Workstream coordination"
        }
    }
}
