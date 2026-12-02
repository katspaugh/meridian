import SwiftUI

enum BotFrequency: String, Codable, CaseIterable {
    case onDemand, hourly, daily, weekly

    var title: String {
        switch self {
        case .onDemand: "On demand"
        case .hourly: "Hourly"
        case .daily: "Daily"
        case .weekly: "Weekly"
        }
    }
}

struct BotProfile: Decodable, Identifiable {
    let id, name, prompt: String
    let frequency: BotFrequency?
    let intervalSeconds, routineIntervalSeconds: Int?

    @MainActor var schedule: String {
        if let frequency {
            return frequency == .onDemand ? "On demand in Home Chat" : frequency.title
        }
        let units = Duration.UnitsFormatStyle.units(width: .wide)
        guard let intervalSeconds else { return "On demand in Home Chat" }
        let interval = Duration.seconds(intervalSeconds).formatted(units)
        if let routineIntervalSeconds {
            let routine = Duration.seconds(routineIntervalSeconds).formatted(units)
            return "Checks active workstreams every \(routine), or as often as every \(interval) when work needs attention."
        }
        if id == "scout" {
            let replies = AttentionNotifications.linearReplyInterval.formatted(units)
            return "Checks for feedback about every \(interval) and pending Linear replies about every \(replies)."
        }
        return "Checks for review requests about every \(interval)."
    }
}

private extension Notification.Name {
    static let botProfilesChanged = Notification.Name("MeridianBotProfilesChanged")
}

struct BotPromptEditor: View {
    let profile: BotProfile?
    let onSave: (BotProfile) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var name: String
    @State private var prompt: String
    @State private var frequency: BotFrequency
    @State private var saving = false
    @State private var error: String?

    init(profile: BotProfile? = nil, onSave: @escaping (BotProfile) -> Void = { _ in }) {
        self.profile = profile
        self.onSave = onSave
        _frequency = State(initialValue: profile?.frequency ?? .onDemand)
        _name = State(initialValue: profile?.name ?? "")
        _prompt = State(initialValue: profile?.prompt ?? "")
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(profile.map { "Edit \($0.name)" } ?? "New bot").font(.headline)
            if profile == nil { TextField("Bot name", text: $name) }
            if profile == nil || profile?.frequency != nil {
                Picker("Schedule", selection: $frequency) {
                    ForEach(BotFrequency.allCases, id: \.self) { Text($0.title).tag($0) }
                }
                Text(frequency == .onDemand ? "Runs when you ask in Home Chat." :
                        "Runs the prompt while Meridian is open and this bot is enabled.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Text("Initial prompt")
            TextEditor(text: $prompt)
                .font(.body)
                .frame(minHeight: 180)
                .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(.quaternary))
                .accessibilityLabel("Initial prompt")
            if profile != nil {
                Text("Future runs use this prompt. To use it in an open Home Chat, exit Claude and reconnect.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let error { Text(error).font(.callout).foregroundStyle(.red).textSelection(.enabled) }
            HStack {
                Spacer()
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                Button(profile == nil ? "Create bot" : "Save") { Task { await save() } }
                    .keyboardShortcut(.defaultAction)
                    .disabled(name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
                              prompt.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }
        .padding(20).frame(width: 460).disabled(saving)
        .interactiveDismissDisabled(saving)
    }

    private func save() async {
        guard !saving else { return }
        saving = true
        defer { saving = false }
        do {
            var fields = ["name": name, "prompt": prompt]
            if profile == nil || profile?.frequency != nil {
                fields["frequency"] = frequency.rawValue
                fields["previousFrequency"] = profile?.frequency?.rawValue
            }
            fields["previousPrompt"] = profile?.prompt
            let data = try await Bridge.run(profile.map { ["bot-prompt", $0.id] } ?? ["bot-create"],
                                            input: try JSONEncoder().encode(fields))
            let saved = try JSONDecoder().decode(BotProfile.self, from: data)
            NotificationCenter.default.post(name: .botProfilesChanged, object: nil)
            onSave(saved)
            dismiss()
        } catch { self.error = error.localizedDescription }
    }
}

struct BotPromptSettings: View {
    @State private var profiles: [BotProfile] = []
    @State private var editing: BotProfile?
    @State private var error: String?
    @State private var reload = 0

    var body: some View {
        Section("Bot schedules and prompts") {
            if profiles.isEmpty && error == nil { ProgressView("Loading prompts…").controlSize(.small) }
            ForEach(profiles) { profile in
                VStack(alignment: .leading, spacing: 5) {
                    HStack {
                        Text(profile.name).fontWeight(.semibold)
                        Spacer()
                        Button(profile.frequency == nil ? "Edit prompt…" : "Edit bot…") { editing = profile }
                            .accessibilityLabel("Edit \(profile.name)")
                    }
                    Text(profile.schedule)
                    Text("Initial prompt: \(profile.prompt)")
                        .font(.caption).foregroundStyle(.secondary).lineLimit(2)
                }
            }
            if let error {
                Text(error).foregroundStyle(.red)
                Button("Retry") { reload += 1 }
            }
        }
        .task(id: reload) {
            do {
                let data = try await Bridge.run(["bot-profiles"])
                guard !Task.isCancelled else { return }
                profiles = try JSONDecoder().decode([BotProfile].self, from: data)
                error = nil
            } catch {
                if !Task.isCancelled { self.error = error.localizedDescription }
            }
        }
        .onReceive(NotificationCenter.default.publisher(for: .botProfilesChanged)) { _ in reload += 1 }
        .sheet(item: $editing) { BotPromptEditor(profile: $0) }
    }
}
