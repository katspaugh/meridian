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
                    Image(systemName: expanded ? "chevron.down" : "chevron.right")
                        .font(.system(size: 8, weight: .semibold)).frame(width: 10)
                    SectionLabel("Bots")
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
        let detail = recent?.summary ?? error ?? fallbackSubtitle(bot, busy: busy)
        let status: (color: Color, label: String) = error != nil ? (.red, "Error")
            : question != nil ? (.orange, "Needs attention")
            : busy || working > 0 ? (.blue, "Running") : (Color.secondary.opacity(0.6), "Idle")
        return Button { openChat(bot.id) } label: {
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 8) {
                    StatusDot(color: status.color).accessibilityLabel(status.label).accessibilityHidden(false)
                    Text(bot.name).fontWeight(.medium).lineLimit(1)
                    Spacer(minLength: 2)
                    if busy {
                        ProgressView().controlSize(.mini)
                    } else if working > 0 {
                        Text("\(working) working").font(.system(size: 11)).monospacedDigit().foregroundStyle(.secondary)
                            .help("\(working) of this bot’s workstreams are running")
                    } else if let time = bot.lastActivity {
                        Text(Date(timeIntervalSince1970: time), format: .relative(presentation: .numeric, unitsStyle: .narrow))
                            .font(.system(size: 11)).monospacedDigit().foregroundStyle(.secondary).lineLimit(1)
                    }
                }
                Text(detail)
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
                    .padding(.leading, 15)
            }
            .padding(.horizontal, 6).padding(.vertical, 5)
            .background(active ? Color.primary.opacity(0.08) : .clear, in: RoundedRectangle(cornerRadius: 8))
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
