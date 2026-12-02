import SwiftUI

struct BotSidebar: View {
    @ObservedObject var store: ManagerStore
    let workingStreamIDs: Set<String>
    let selectedBot: String?
    let query: String
    let openChat: (String) -> Void
    @State private var expanded = true
    @State private var addingBot = false
    @State private var editing: BotProfile?
    @State private var editError: String?

    var body: some View {
        DisclosureGroup(isExpanded: $expanded) {
            ForEach(store.state?.bots ?? []) { bot in
                if query.isEmpty || bot.name.localizedStandardContains(query) ||
                    bot.description.localizedStandardContains(query) {
                    botRow(bot)
                }
            }
        } label: {
            HStack {
                Button { expanded.toggle() } label: {
                    SectionLabel("Bots")
                        .frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
                }
                .accessibilityLabel(expanded ? "Collapse bots" : "Expand bots")
                Button { addingBot = true } label: { Image(systemName: "plus") }
                    .accessibilityLabel("Add bot").help("Add bot")
                SettingsLink { Image(systemName: "slider.horizontal.3") }
                    .help("Bot settings")
            }
            .buttonStyle(.plain)
            .foregroundStyle(.secondary)
        }
        .sheet(isPresented: $addingBot) {
            BotPromptEditor { profile in
                expanded = true
                openChat(profile.id)
                Task { await store.refresh() }
            }
        }
        .sheet(item: $editing) { profile in
            BotPromptEditor(profile: profile) { _ in Task { await store.refresh() } }
        }
        .alert("Couldn’t open bot editor", isPresented: Binding(
            get: { editError != nil }, set: { if !$0 { editError = nil } }
        )) { Button("OK") {} } message: { Text(editError ?? "") }
        .onChange(of: selectedBot) { _, selected in
            if selected != nil { expanded = true }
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
        return HStack(spacing: 6) {
            Button { openChat(bot.id) } label: {
                HStack(spacing: 6) {
                    if bot.hasWorker {
                        Image(systemName: "calendar.badge.clock")
                            .foregroundStyle(.secondary)
                            .accessibilityLabel("Scheduled")
                            .overlay(alignment: .topTrailing) {
                                StatusDot(color: status.color, size: 5).offset(x: 2, y: -2)
                            }
                    } else {
                        StatusDot(color: status.color)
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text(bot.name).fontWeight(.medium).lineLimit(1)
                        HStack(spacing: 4) {
                            Text(bot.enabled ? detail : "Paused").lineLimit(1)
                            if let time = bot.lastActivity {
                                Text(Date(timeIntervalSince1970: time), format: .relative(presentation: .numeric, unitsStyle: .narrow))
                                    .monospacedDigit().lineLimit(1)
                            }
                        }.font(.caption).foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 0)
                    if busy {
                        ProgressView().controlSize(.mini)
                    } else if working > 0 {
                        Text("\(working)").font(.caption).monospacedDigit().foregroundStyle(.secondary)
                            .accessibilityLabel("\(working) working")
                    }
                }
                .contentShape(Rectangle())
            }
            .accessibilityValue(status.label)
            .help(error.map { $0 == detail ? detail : detail + "\n" + $0 } ?? detail)
            Button {
                Task {
                    do {
                        let data = try await Bridge.run(["bot-profile", bot.id])
                        editing = try JSONDecoder().decode(BotProfile.self, from: data)
                    } catch { editError = error.localizedDescription }
                }
            } label: {
                Image(systemName: "pencil").frame(width: 20, height: 22)
            }
            .accessibilityLabel("Edit \(bot.name)").help("Edit \(bot.name)")
            BotEnabledToggle(store: store, bot: bot)
                .labelsHidden().toggleStyle(.switch).controlSize(.mini)
        }
        .buttonStyle(.plain)
        .padding(.trailing, 4).padding(.vertical, 4)
        .background(active ? Color.primary.opacity(0.08) : .clear, in: RoundedRectangle(cornerRadius: 8))
    }

    private func fallbackSubtitle(_ bot: SoulBot, busy: Bool) -> String {
        if !bot.hasWorker { return "Home Chat" }
        switch bot.id {
        case "scout": return busy ? "Checking GitHub and Linear…" : "GitHub and Linear feedback"
        case "reviews": return busy ? "Checking PR review requests…" : "Pull request reviews"
        case "manager": return busy ? "Preparing the workstream briefing…" : "Workstream coordination"
        default: return bot.description
        }
    }
}

struct BotEnabledToggle: View {
    @ObservedObject var store: ManagerStore
    let bot: SoulBot

    var body: some View {
        Toggle(bot.name, isOn: Binding(
            get: { store.pendingEnabled[bot.id] ?? bot.enabled },
            set: { enabled in Task { await store.setEnabled(enabled, for: bot.id) } }
        ))
        .disabled(store.pendingEnabled[bot.id] != nil)
        .accessibilityLabel("\(bot.name) enabled")
        .help(bot.enabled ? "Pause \(bot.name)" : "Resume \(bot.name)")
    }
}
