import SwiftUI

private struct AppPreferences: Decodable {
    let linearStored, linearEnvironment: Bool
    let botAgent: String?
    let agents: [String]
    /// What the core's shadow found so far.
    let shadow: String?
}

private let agentNames = ["claude": "Claude Code", "codex": "Codex"]
private struct SettingsResult: Decodable { let ok: Bool; let message: String }

struct AppSettingsView: View {
    @ObservedObject var manager: ManagerStore
    @Environment(\.openWindow) private var openWindow
    @State private var linearStored = false
    @State private var linearEnvironment = false
    @State private var botAgent: String?
    @State private var agents: [String] = []
    @State private var shadow: String?
    @State private var key = ""
    @State private var busy = false
    @State private var loaded = false
    @State private var message = ""
    @State private var failed = false
    @State private var removing = false
    @State private var profiles: [BotProfile]?
    @State private var editing: BotProfile?
    @State private var deleting: BotProfile?
    @State private var profileRevision = 0
    @State private var profileError: String?

    private func load() async throws {
        let data = try await Bridge.run(["settings", "state"])
        let state = try JSONDecoder().decode(AppPreferences.self, from: data)
        linearStored = state.linearStored
        linearEnvironment = state.linearEnvironment
        botAgent = state.botAgent
        agents = state.agents
        shadow = state.shadow
        loaded = true
    }

    private func perform(_ action: String, payload: [String: Any]? = nil) {
        Task {
            busy = true
            failed = false
            defer { busy = false }
            do {
                let input = try payload.map { try JSONSerialization.data(withJSONObject: $0) }
                let data = try await Bridge.run(["settings", action], input: input)
                let result = try JSONDecoder().decode(SettingsResult.self, from: data)
                message = result.message
                if action == "save-linear" { key = "" }
                try await load()
            } catch {
                failed = true
                message = error.localizedDescription
            }
        }
    }

    private var botSettings: some View {
        Section("Bots") {
            if agents.isEmpty {
                Text("Install Claude Code or Codex to use bots.").foregroundStyle(.secondary)
            } else {
                Picker("Bot agent", selection: Binding(
                    get: { botAgent ?? agents[0] },
                    set: { value in
                        guard value != botAgent else { return }
                        botAgent = value
                        perform("bot-agent", payload: ["agent": value])
                    }
                )) {
                    ForEach(agents, id: \.self) { agent in
                        Text(agentNames[agent] ?? agent).tag(agent)
                    }
                }
            }
            if profiles == nil && profileError == nil {
                ProgressView("Loading bots…").controlSize(.small)
            }
            if profiles?.isEmpty == true { Text("No bots").foregroundStyle(.secondary) }
            ForEach(profiles ?? []) { profile in
                VStack(alignment: .leading, spacing: 5) {
                    HStack(spacing: 10) {
                        Text(profile.name).fontWeight(.semibold)
                        Spacer()
                        if profile.id == "reviewer" {
                            // Reviewer instructions and switches live in the Workflow screen's Review panel.
                            Button("Edit in Workflow") {
                                WorkflowLink.open(.review)
                                openWindow(id: "dashboard")
                            }
                            .buttonStyle(.link)
                        } else {
                            Button { editing = profile } label: { Image(systemName: "pencil") }
                                .accessibilityLabel("Edit \(profile.name)").help("Edit \(profile.name)")
                        }
                        Button { deleting = profile } label: { Image(systemName: "trash") }
                            .accessibilityLabel("Delete \(profile.name)").help("Delete \(profile.name)")
                        if let bot = manager.state?.bots.first(where: { $0.id == profile.id }) {
                            BotEnabledToggle(store: manager, bot: bot)
                                .labelsHidden().toggleStyle(.switch).controlSize(.small)
                        }
                    }.buttonStyle(.borderless)
                    Text(profile.schedule)
                    Text("Initial prompt: \(profile.prompt)")
                        .font(.caption).foregroundStyle(.secondary).lineLimit(2)
                }
            }
            if let profileError {
                Text(profileError).foregroundStyle(.red)
                Button("Retry") { profileRevision += 1 }
            }
        }
    }

    private func deleteBot(_ profile: BotProfile) {
        busy = true
        Task {
            defer { busy = false }
            do {
                _ = try await Bridge.run(["bot-delete", profile.id])
                profiles?.removeAll { $0.id == profile.id }
                NotificationCenter.default.post(name: .botProfilesChanged, object: nil)
                await manager.refresh()
            } catch { profileError = error.localizedDescription }
        }
    }

    var body: some View {
        Form {
            botSettings
            Section("Linear") {
                Text(linearStored ? "API key saved in macOS Keychain" : "No API key saved")
                    .foregroundStyle(.secondary)
                if linearEnvironment {
                    Text("A key from the app’s launch environment takes precedence over the saved key.")
                        .font(.caption).foregroundStyle(.secondary)
                }
                SecureField(linearStored ? "Replacement API key" : "Personal API key", text: $key)
                    .textContentType(.password)
                HStack {
                    Button("Verify and save key") { perform("save-linear", payload: ["key": key]) }
                        .disabled(key.isEmpty)
                    Button("Test connection") { perform("test-linear") }
                        .disabled(!linearStored && !linearEnvironment)
                    if linearStored {
                        Button("Remove key", role: .destructive) { removing = true }
                    }
                }
                Link("Create a Linear API key", destination: URL(string: "https://linear.app/settings/api")!)
                    .font(.caption)
                Text("Use read access for issue context, comment creation to ask questions, and write access to share review attachments.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("GitHub") {
                Text("Uses your GitHub CLI account. Run gh auth login in Terminal to connect it.")
                    .font(.callout).foregroundStyle(.secondary)
                Button("Test GitHub connection") { perform("test-github") }
            }
            if let shadow {
                Section("Core") { LabeledContent("Shadow comparison", value: shadow) }
            }
            if !message.isEmpty {
                Text(message).font(.callout).foregroundStyle(failed ? Color.red : Color.secondary)
                    .textSelection(.enabled)
            }
            if busy { ProgressView().controlSize(.small) }
        }
        .formStyle(.grouped)
        .frame(width: 560, height: 620)
        .disabled(busy || !loaded)
        .task {
            busy = true
            defer { busy = false }
            do { try await load() }
            catch { failed = true; message = error.localizedDescription }
        }
        .task(id: profileRevision) {
            do {
                let data = try await Bridge.run(["bot-profiles"])
                guard !Task.isCancelled else { return }
                profiles = try JSONDecoder().decode([BotProfile].self, from: data)
                profileError = nil
            } catch { if !Task.isCancelled { profileError = error.localizedDescription } }
        }
        .onReceive(NotificationCenter.default.publisher(for: .botProfilesChanged)) { _ in profileRevision += 1 }
        .sheet(item: $editing) { profile in
            BotPromptEditor(profile: profile, close: { editing = nil })
        }
        .alert("Delete \(deleting?.name ?? "bot")?", isPresented: Binding(
            get: { deleting != nil }, set: { if !$0 { deleting = nil } }
        ), presenting: deleting) { profile in
            Button("Cancel", role: .cancel) {}
            Button("Delete", role: .destructive) { deleteBot(profile) }
        } message: { _ in
            Text("This removes the bot from Meridian and stops future scheduled runs.")
        }
        .onDisappear { key = "" }
        .confirmationDialog("Remove the saved Linear key?", isPresented: $removing) {
            Button("Remove key", role: .destructive) { perform("remove-linear") }
        } message: {
            Text("Linear monitoring will stop unless a key is supplied by the app’s launch environment.")
        }
    }
}
