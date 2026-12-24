import SwiftUI

struct ManagerAsk: Decodable, Identifiable { let id: Int; let time: Double; let bot, stream, terminal, summary, recommendation: String; let options: [String] }
struct ManagerDecision: Decodable { let decision, why, undo: String }
struct ManagerEvent: Decodable, Identifiable { let id: Int; let time: Double; let bot, stream, terminal, trigger, verdict, summary, message: String; let seen: Bool; let decisions: [ManagerDecision] }
struct ManagerChatMessage: Decodable, Identifiable { let id: Int; let time: Double; let role, text: String }
struct SoulBot: Decodable, Identifiable {
    let id, name, description: String
    let enabled, due, hasWorker: Bool
    let lastActivity: Double?
    let errors, streams: [String]
}

struct ManagerState: Decodable { let bots: [SoulBot]; let paused, briefingStale, sweepDue: Bool; let briefing: String; let briefingTime: Double?; let asks: [ManagerAsk]; let events: [ManagerEvent]; let chat: [ManagerChatMessage]; let unseen: Int; let messages: [ManagerMessage]; let unread: Int; let commentErrors: [String]? }

@MainActor final class ManagerStore: ObservableObject {
    @Published var state: ManagerState?
    @Published private(set) var loadError: String?
    @Published private(set) var running: Set<String> = []
    @Published private(set) var failures: [String: String] = [:]
    @Published private(set) var pendingEnabled: [String: Bool] = [:]
    /// When the shown state was built (seconds since 1970, before anything was read), and the newest the refresh
    /// loop has acted on.
    private var stateBuilt = -Double.infinity
    private var takenBuilt = -Double.infinity
    /// When each bot's last run here ended. A state built before then may still call it due.
    private var finished = [String: Double]()
    /// The shown state is watch's latest, so watch's word that a later build found it unchanged makes it that new.
    private var shownFromFeed = false
    private let run: ([String]) async throws -> Data
    private let clock: () -> Double
    /// Set while watch pushes states, so a scheduled run need not ask for one.
    var followsFeed: () -> Bool = { false }

    init(run: @escaping ([String]) async throws -> Data = { try await Bridge.run($0) },
         clock: @escaping () -> Double = { Date().timeIntervalSince1970 }) {
        self.run = run
        self.clock = clock
    }

    /// Returns whether a fresh state was loaded; on failure the previous state stays.
    @discardableResult func refresh() async -> Bool {
        let built = clock()
        do {
            let data = try await run(["manager-state"])
            return apply(try JSONDecoder().decode(ManagerState.self, from: data), built: built, fromFeed: false)
        } catch {
            if built >= stateBuilt { loadError = error.localizedDescription }
            return false
        }
    }

    /// Shows a state built at `built`, unless a newer one is shown. Returns whether it was shown.
    @discardableResult func apply(_ loaded: ManagerState, built: Double, fromFeed: Bool) -> Bool {
        // A time in the future is from before the clock was set back.
        guard built >= stateBuilt || stateBuilt > clock() else { return false }
        stateBuilt = built
        shownFromFeed = fromFeed
        loadError = nil
        state = loaded
        return true
    }

    /// watch built the state again at `built` and found it unchanged. The shown state is then as new as that build,
    /// so a bot that is still due after its last run, say a failed one, is started again, as when every loop asked.
    func confirm(built: Double) {
        guard shownFromFeed, built > stateBuilt || stateBuilt > clock() else { return }
        stateBuilt = built
    }

    /// watch sent a snapshot without a Manager state: the shown one is no longer its latest.
    func feedStateMissing() { shownFromFeed = false }

    /// An error from watch, shown like a failed manager-state call until a state comes again.
    func showError(_ message: String) { loadError = message }

    /// Whether a state came since the last call: the refresh loop starts due bots only then.
    func takeNewState() -> Bool {
        defer { takenBuilt = stateBuilt }
        return stateBuilt > takenBuilt
    }

    /// Whether the loop may start this bot: it is due in a state built after its last run here ended.
    func due(_ bot: SoulBot) -> Bool {
        bot.due && !running.contains(bot.id) && stateBuilt > (finished[bot.id] ?? -Double.infinity)
    }

    func runBot(_ bot: String, excluding terminal: String? = nil, manual: Bool = false) async {
        guard running.insert(bot).inserted else { return }
        failures[bot] = nil
        defer { running.remove(bot) }
        do {
            _ = try await run(["bot-run", bot, manual ? "manual" : "scheduled"] + (terminal.map { [$0] } ?? []))
        } catch { failures[bot] = error.localizedDescription }
        finished[bot] = clock()
        // The run's writes reach watch, which sends the next state; the owner's own click still refreshes at once.
        if manual || !followsFeed() { await refresh() }
    }

    func setEnabled(_ enabled: Bool, for bot: String) async {
        guard pendingEnabled[bot] == nil else { return }
        pendingEnabled[bot] = enabled
        defer { pendingEnabled[bot] = nil }
        do {
            _ = try await run(["bot-pause", bot, enabled ? "0" : "1"])
            failures[bot] = nil
        } catch { failures[bot] = error.localizedDescription }
        await refresh()
    }
    func markSeen(_ bot: String, events: [ManagerEvent]) async {
        let ids = events.filter { $0.bot == bot && !$0.seen }.map { String($0.id) }
        if !ids.isEmpty { await perform(["manager-seen"] + ids) }
    }

    func dismiss(_ ask: ManagerAsk) async { await perform(["manager-dismiss", String(ask.id)]) }

    func act(_ message: ManagerMessage, _ action: String, index: Int? = nil) async -> Bool {
        let args = ["manager-message", String(message.id), String(message.revision), action] + (index.map { [String($0)] } ?? [])
        let data = try? await run(args)
        await refresh()
        return data.flatMap { try? JSONDecoder().decode(ManagerActionResult.self, from: $0) }?.ok == true
    }
    func askAction(_ ask: ManagerAsk, _ action: String) async { await perform(["manager-ask-action", String(ask.id), action]) }
    func readAsk(_ ask: ManagerAsk) async { await perform(["manager-ask-seen", String(ask.id)]) }

    private func perform(_ args: [String]) async {
        _ = try? await run(args)
        await refresh()
    }
}

/// Full question details shown from the inspector.
struct ManagerAskDetails: View {
    let ask: ManagerAsk

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(ask.summary).fontWeight(.semibold)
            ForEach(Array(ask.options.enumerated()), id: \.offset) { _, option in
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text("•").foregroundStyle(.secondary)
                    Text(option)
                }
            }
            if !ask.recommendation.isEmpty {
                Text("Recommended: \(ask.recommendation)").foregroundStyle(.secondary)
            }
        }
        .fixedSize(horizontal: false, vertical: true)
        .textSelection(.enabled)
    }
}

struct ManagerActionResult: Decodable { let ok: Bool }
struct ManagerButton: Decodable { let label, action, terminal, value: String }
struct ManagerMessage: Decodable, Identifiable {
    let id, revision: Int
    let time: Double
    let stream, terminal, kind, text, rule: String
    let seen: Bool
    let buttons: [ManagerButton]
    /// The pull request head a "ready" card names; the message body persists it. Absent on other kinds.
    var head: String? = nil

    /// One notification per pull request head. Without a head, one per revision.
    var readyNotificationID: String {
        if let head, !head.isEmpty { "ready/\(id)/\(head)" } else { "ready/\(id)/\(revision)" }
    }
}

struct ManagerMessageCard: View {
    let message: ManagerMessage
    @ObservedObject var store: ManagerStore
    let terminals: [WorkstreamTerminal]
    let open: (String) -> Void
    var markWhenVisible = false
    @State private var saving: Int?
    @State private var acting = false
    @State private var failed = false

    private func disabled(_ button: ManagerButton) -> Bool {
        acting || (button.action == "tell" && !terminals.contains {
            $0.id == button.terminal && $0.live && ["Review", "Ready"].contains($0.state) && ["claude", "codex", "agy", "opencode"].contains($0.provider)
        })
    }
    private func act(_ index: Int) {
        let button = message.buttons[index]
        Task {
            acting = true
            defer { acting = false }
            let ok = await store.act(message, button.action, index: index)
            failed = !ok
            if ok && button.action == "open" {
                if let url = URL(string: button.value), ["https", "http"].contains(url.scheme ?? "") {
                    NSWorkspace.shared.open(url)
                } else { open(button.terminal) }
            }
        }
    }
    private func markRead() {
        guard markWhenVisible, NSApp.isActive, !message.seen else { return }
        Task { _ = await store.act(message, "seen") }
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(message.text).font(.callout).lineLimit(2).minimumScaleFactor(0.85)
                .foregroundStyle(message.kind == "status" ? Color.secondary : Color.primary)
                .frame(maxWidth: .infinity, minHeight: 34, alignment: .topLeading)
            HStack(spacing: 6) {
                ForEach(Array(message.buttons.enumerated()), id: \.offset) { index, button in
                    let control = Button(button.label) {
                        if button.action == "save" { saving = index } else { act(index) }
                    }
                    .disabled(disabled(button))
                    .help(disabled(button) && button.action == "tell" ? "Agent is busy" : button.label)
                    // The first button is the suggested action.
                    if index == 0 { control.buttonStyle(.borderedProminent) } else { control }
                }
                if failed { Image(systemName: "exclamationmark.circle").help("Action could not run. Refresh and try again.") }
            }.controlSize(.small).frame(height: 22)
        }
        .popover(isPresented: Binding(get: { saving != nil }, set: { if !$0 { saving = nil } })) {
            VStack(alignment: .leading, spacing: 12) {
                Text("Save project rule?").font(.headline)
                ScrollView { Text(message.rule).textSelection(.enabled) }.frame(maxHeight: 240)
                HStack {
                    Button("Cancel") { saving = nil }
                    Button("Save") { if let index = saving { act(index) }; saving = nil }
                }
            }.padding(16).frame(width: 340)
        }
        .onAppear { markRead() }
        .onChange(of: message.revision) { _, _ in saving = nil; markRead() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in markRead() }
    }
}

/// The "From Manager" card at the foot of the sidebar. With a workstream selected it pages through that
/// workstream's questions and suggestions; elsewhere it pages through everything the bots have raised.
struct ManagerSlot: View {
    /// The selected workstream, or nil for every workstream.
    let stream: Stream?
    var streams: [Stream] = []
    /// Retro's pending proposals, shown on the overview card. They are approved in the Standing rules panel.
    var retro: [RetroProposal] = []
    var openRetro: () -> Void = {}
    let asks: [ManagerAsk]
    @ObservedObject var store: ManagerStore
    /// Opens a workstream's conversation: the workstream ID, then a terminal ID or "".
    let openTerminal: (String, String) -> Void
    @State private var detailAsk: ManagerAsk?
    @State private var page = 0
    private var messages: [ManagerMessage] {
        let order = ["ready": 0, "rule": 1, "reminder": 1, "next": 2, "status": 3]
        return (store.state?.messages ?? []).filter { stream == nil ? !$0.stream.isEmpty : $0.stream == stream?.id }.sorted {
            (order[$0.kind] ?? 4, -$0.time) < (order[$1.kind] ?? 4, -$1.time)
        }
    }
    /// What one page of the card shows. Retro's proposals share a single page after the asks and messages.
    enum Page: Equatable { case ask(Int), message(Int), retro, nothing }
    nonisolated static func page(_ index: Int, asks: Int, messages: Int, retro: Bool) -> Page {
        if index < asks { return .ask(index) }
        if index - asks < messages { return .message(index - asks) }
        return retro && index == asks + messages ? .retro : .nothing
    }
    private var retroPages: Int { retro.isEmpty ? 0 : 1 }
    private var count: Int { asks.count + messages.count + retroPages }
    private var index: Int { min(page, max(0, count - 1)) }
    private var current: Page { Self.page(index, asks: asks.count, messages: messages.count, retro: !retro.isEmpty) }
    private func workstream(_ id: String) -> Stream? { stream?.id == id ? stream : streams.first { $0.id == id } }
    /// Only the card for an open workstream marks what it shows as read; the overview card just previews.
    private func readAsk() {
        guard stream != nil, NSApp.isActive, index < asks.count else { return }
        let ask = asks[index]
        Task { await store.readAsk(ask) }
    }
    /// "From Manager" beside a workstream; elsewhere the bot and the workstream the item is about.
    private var sender: String {
        let page = current
        let bot = switch page {
        case let .ask(i): asks[i].bot
        case .retro: "retro"
        case .message, .nothing: "manager"
        }
        let name = store.state?.bots.first { $0.id == bot }?.name ?? "Manager"
        guard stream == nil else { return "From " + name }
        let id = switch page {
        case let .ask(i): asks[i].stream
        case let .message(i): messages[i].stream
        case .retro, .nothing: ""
        }
        return [name, workstream(id)?.title ?? id].filter { !$0.isEmpty }.joined(separator: " · ")
    }
    var body: some View {
        // Away from a workstream an empty card is noise, so it only appears when a bot has something to say.
        if stream != nil || count > 0 { card }
    }
    private var card: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                StatusDot(color: count > 0 ? .orange : Color.secondary.opacity(0.6))
                Text(sender).lineLimit(1).truncationMode(.tail).help(sender)
                Spacer()
                if count > 1 {
                    Button { page = (index + count - 1) % count } label: { Image(systemName: "chevron.left") }
                        .accessibilityLabel("Previous")
                    Text("\(index + 1) of \(count)").monospacedDigit()
                    Button { page = (index + 1) % count } label: { Image(systemName: "chevron.right") }
                        .accessibilityLabel("Next")
                }
            }
            .buttonStyle(.plain).font(.system(size: 11.5)).foregroundStyle(.secondary).frame(height: 16)
            switch current {
            case let .ask(i):
                let ask = asks[i]
                VStack(alignment: .leading, spacing: 8) {
                    Text(String(ask.summary.prefix(100))).font(.callout).lineLimit(2).minimumScaleFactor(0.85)
                        .frame(maxWidth: .infinity, minHeight: 34, alignment: .topLeading)
                    HStack(spacing: 6) {
                        Button("Open") { Task { await store.askAction(ask, "open"); openTerminal(ask.stream, ask.terminal) } }
                            .buttonStyle(.borderedProminent)
                        Button("Details") { Task { await store.askAction(ask, "details"); detailAsk = ask } }
                        if count > 1 { Button("Later") { page = (index + 1) % count } }
                    }.controlSize(.small).frame(height: 22)
                }
            case let .message(i):
                messageCard(messages[i])
            case .nothing:
                nothingCard
            case .retro:
                VStack(alignment: .leading, spacing: 8) {
                    Text("Retro proposed \(retro.count) change\(retro.count == 1 ? "" : "s") to standing rules or Reviewer instructions.")
                        .font(.callout).lineLimit(2).minimumScaleFactor(0.85)
                        .frame(maxWidth: .infinity, minHeight: 34, alignment: .topLeading)
                    HStack(spacing: 6) {
                        Button("Review", action: openRetro).buttonStyle(.borderedProminent)
                        if count > 1 { Button("Later") { page = (index + 1) % count } }
                    }.controlSize(.small).frame(height: 22)
                }
            }
        }
        .padding(12)
        .frame(height: 120, alignment: .top).clipped().background(.bar)
        .clipShape(RoundedRectangle(cornerRadius: 9))
        .overlay(RoundedRectangle(cornerRadius: 9).strokeBorder(Color.primary.opacity(0.08)))
        .padding(.horizontal, 10).padding(.bottom, 10).padding(.top, 4)
        .popover(item: $detailAsk) { ask in
            VStack(alignment: .leading, spacing: 12) {
                ManagerAskDetails(ask: ask)
                if let stream = workstream(ask.stream) { LinearQuestionAction(stream: stream, ask: ask) }
                Button("Dismiss") { Task { await store.dismiss(ask); detailAsk = nil } }
            }.padding(16).frame(width: 340)
        }
        .onChange(of: stream?.id) { _, _ in page = 0; detailAsk = nil; readAsk() }
        .onChange(of: index) { _, _ in readAsk() }
        .onChange(of: asks.map(\.id)) { _, _ in readAsk() }
        .onAppear { readAsk() }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in readAsk() }
    }
    private func messageCard(_ message: ManagerMessage) -> some View {
        ManagerMessageCard(message: message, store: store,
                           terminals: workstream(message.stream)?.terminals ?? [],
                           open: { openTerminal(message.stream, $0) }, markWhenVisible: stream != nil)
            .id(message.id)
    }
    private var nothingCard: some View {
        Text("Nothing from Meridian").font(.callout).foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }
}


/// Comments without a matching workstream must also be visible when no stream is selected.
struct CommentInbox: View {
    @ObservedObject var store: ManagerStore
    let newWorkstream: () -> Void
    private var asks: [ManagerAsk] { (store.state?.asks ?? []).filter { $0.stream.isEmpty } }
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                Text("Comment follow-ups").font(.headline)
                if store.state?.bots.first(where: { $0.id == "scout" })?.enabled == false {
                    Text("Scout is paused.").foregroundStyle(.secondary)
                }
                ForEach(store.state?.commentErrors ?? [], id: \.self) { Text($0).font(.callout).textSelection(.enabled) }
                if asks.isEmpty { Text("No comments need a new workstream.").foregroundStyle(.secondary) }
                ForEach(asks) { ask in
                    CommentFollowUpCard(ask: ask, store: store, newWorkstream: newWorkstream)
                    Divider()
                }
            }.padding(16)
        }.frame(width: 420, height: 360)
    }
}


private struct CommentFollowUpCard: View {
    let ask: ManagerAsk
    @ObservedObject var store: ManagerStore
    let newWorkstream: () -> Void
    private var source: URL? {
        guard let url = URL(string: ask.recommendation), url.scheme == "https" else { return nil }
        return url
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(ask.summary).font(.callout).lineLimit(3)
            HStack {
                if let source { Link("View comment", destination: source) }
                Button("New workstream", action: newWorkstream)
                Button("Dismiss") { Task { await store.dismiss(ask) } }
            }.controlSize(.small)
            if ask.summary.count > 190 || (source == nil && !ask.recommendation.isEmpty) {
                DisclosureGroup("Details") { ManagerAskDetails(ask: ask).font(.callout) }
            }
        }
    }
}
