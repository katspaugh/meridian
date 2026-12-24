import SwiftUI
import MarkdownUI

func managerAge(_ time: Double) -> String {
    let seconds = max(0, Int(Date().timeIntervalSince1970 - time))
    switch seconds {
    case ..<60: return "just now"
    case ..<3600: return "\(seconds / 60) min ago"
    case ..<86_400: return "\(seconds / 3600) hr ago"
    default: return Date(timeIntervalSince1970: time).formatted(date: .abbreviated, time: .shortened)
    }
}

struct ManagerView: View {
    @ObservedObject var store: ManagerStore
    let bot: SoulBot
    let streams: [Stream]
    let pulls: [String: PullRequest]
    let openStream: (Stream) -> Void
    let openBlocker: (Stream, BeadsTask) -> Void
    let appearance: String?
    var visible = true
    var focusRequest: UUID? = nil
    var loadSocket: (String) async throws -> String = { botID in
        let data = try await Bridge.run(["bot-terminal", botID])
        return String(decoding: data, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
    }
    @State private var socket: String?
    @State private var terminalError: String?
    @State private var launchID = UUID()
    @AppStorage("botPanelVisible") private var panelVisible = true
    @State private var unread: Set<Int> = []
    @State private var otherBlockersExpanded = false
    @State private var unfoldedRows: Set<String> = []
    @State private var showsDone = false

    private var state: ManagerState? { store.state }
    private var asks: [ManagerAsk] { state?.asks.filter { $0.bot == bot.id } ?? [] }
    private var events: [ManagerEvent] { state?.events.filter { $0.bot == bot.id } ?? [] }
    /// Lead's list, when the bridge keeps a ledger. Other bots show their questions as cards.
    private var lead: LeadGroups? {
        guard bot.id == "manager", let commitments = state?.commitments else { return nil }
        return LeadGroups(commitments: commitments, asks: asks, now: Date())
    }
    private var running: Bool { store.running.contains(bot.id) }

    private func stream(_ id: String) -> Stream? { streams.first { $0.id == id } }

    var body: some View {
        VStack(spacing: 0) {
            if let error = store.failures[bot.id] {
                Label(error, systemImage: "exclamationmark.triangle.fill")
                    .font(.callout).foregroundStyle(.red).textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 12).padding(.vertical, 8)
                    .background(Color.red.opacity(0.08))
            }
            // The terminal keeps its place whether or not the panel is shown, so toggling never reconnects it.
            SidePanelSplit(widthKey: "botPanelWidth", defaultWidth: 340, showsPanel: panelVisible,
                           range: 260...420, mainMinWidth: 260) {
                if bot.hasWorker || bot.enabled {
                    terminal
                } else {
                    ContentUnavailableView("Bot paused", systemImage: "pause.circle",
                                           description: Text("Resume this bot to open Home Chat."))
                }
            } panel: {
                if visible {
                    panel
                } else {
                    Color.clear
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task(id: visible) {
            guard visible else { return }
            if state == nil { await store.refresh() }
            // Opening the view is not a request for a consult; an out-of-date briefing waits ten minutes.
            guard bot.id == "manager", let state, !state.paused, state.briefing.isEmpty
                    || (state.briefingStale && Date().timeIntervalSince1970 - (state.briefingTime ?? 0) > 600)
            else { return }
            await store.runBot(bot.id, manual: true)
        }
    }

    private var panel: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                SectionLabel(bot.id == "manager" ? "Briefing" : "Overview")
                Spacer(minLength: 8)
                if bot.id == "manager", let time = state?.briefingTime, !(state?.briefing.isEmpty ?? true) {
                    Group {
                        if state?.briefingStale == true {
                            Text("Out of date · \(managerAge(time))").foregroundStyle(.orange)
                        } else {
                            Text("Updated \(managerAge(time))").foregroundStyle(.secondary)
                        }
                    }
                    .lineLimit(1).truncationMode(.middle)
                }
                if bot.hasWorker { runButton }
            }
            .font(.caption)
            .padding(.horizontal, 16).frame(height: 44)
            Divider()
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 10) {
                    summary.padding(.horizontal, 4).padding(.bottom, 8)
                    if let lead {
                        LeadCommitmentsList(groups: lead, streams: streams, unfolded: $unfoldedRows, showsDone: $showsDone,
                                            openStream: openStream,
                                            setHolder: { holder, stream in Task { await store.setHolder(holder, for: stream) } }) {
                            askCard($0, titled: false)
                        }
                    } else {
                        ForEach(asks) { askCard($0) }
                    }
                    if bot.id == "manager" { otherBlockers }
                    ForEach(bot.errors, id: \.self) { error in
                        Label(error, systemImage: "exclamationmark.triangle.fill")
                            .font(.callout).foregroundStyle(.red).textSelection(.enabled)
                            .padding(.horizontal, 4)
                    }
                    if bot.id == "manager", let history = state?.chat, !history.isEmpty {
                        DisclosureGroup("Previous chat") {
                            ForEach(history) { message in
                                VStack(alignment: .leading) {
                                    Text(message.role == "user" ? "You" : "Meridian").font(.caption.bold())
                                    Text(message.text).textSelection(.enabled)
                                }.frame(maxWidth: .infinity, alignment: .leading)
                            }
                        }
                        .font(.callout).padding(.horizontal, 4)
                    }
                    activity.padding(.horizontal, 4).padding(.top, 10)
                }
                .padding(.horizontal, 12).padding(.top, 14).padding(.bottom, 20)
            }
        }
        .background(Color.primary.opacity(0.02))
    }

    private func botMarkdown(_ text: String) -> some View {
        Markdown(text)
            .markdownTextStyle { FontSize(13) }
            .markdownImageProvider(.asset)
            .markdownInlineImageProvider(.asset)
            .textSelection(.enabled)
            .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder private var summary: some View {
        if bot.id == "manager" {
            if let text = state?.briefing, !text.isEmpty {
                botMarkdown(text)
            } else {
                Text("No briefing yet. Refresh to get one.").font(.callout).foregroundStyle(.secondary)
            }
        } else {
            Text(bot.description).font(.callout).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    private var runButton: some View {
        Button { Task { await store.runBot(bot.id, manual: true) } } label: {
            if running {
                ProgressView().controlSize(.mini).frame(width: 44)
            } else {
                Text(bot.id == "manager" ? "Refresh" : "Run now")
            }
        }
        .controlSize(.small)
        .disabled(running || (bot.id != "manager" && !bot.enabled))
        .accessibilityLabel("Run \(bot.name) now")
        .help(bot.description)
    }

    private func askCard(_ ask: ManagerAsk, titled: Bool = true) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if titled, !ask.stream.isEmpty {
                HStack(spacing: 8) {
                    Text(ask.stream).font(.system(size: 11.5, design: .monospaced)).foregroundStyle(.secondary)
                    if let stream = stream(ask.stream) {
                        Text(stream.title).fontWeight(.medium).lineLimit(1).truncationMode(.tail)
                    }
                }
                .help(stream(ask.stream)?.title ?? ask.stream)
            }
            ManagerAskDetails(ask: ask).font(.callout)
            HStack(spacing: 6) {
                if let stream = stream(ask.stream) {
                    Button("Open workstream") { openStream(stream) }.buttonStyle(.borderedProminent)
                    LinearQuestionAction(stream: stream, ask: ask)
                }
                if ask.stream.isEmpty, let url = URL(string: ask.recommendation), url.scheme == "https" {
                    Link("View source", destination: url)
                }
                Button("Dismiss") { Task { await store.dismiss(ask) } }
            }
            .controlSize(.small).padding(.top, 2)
        }
        .frame(maxWidth: .infinity, alignment: .leading).padding(12)
        .card()
    }

    /// Blocked tasks that wait for you to act, in workstreams without a card or a **Needs you** row above.
    @ViewBuilder private var otherBlockers: some View {
        let covered = lead?.needsYouStreams ?? Set(asks.map(\.stream))
        let blocked = streams.filter { $0.state != "Done" && !covered.contains($0.id) }.flatMap { stream in
            stream.tasks.filter { $0.needsOwner }.map { (stream: stream, task: $0) }
        }
        if !blocked.isEmpty {
            DisclosureGroup(isExpanded: $otherBlockersExpanded) {
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(blocked, id: \.task.id) { entry in
                        Button { openBlocker(entry.stream, entry.task) } label: {
                            HStack(alignment: .firstTextBaseline, spacing: 8) {
                                Text(entry.task.id).font(.system(size: 11.5, design: .monospaced)).foregroundStyle(.secondary)
                                    .frame(width: 84, alignment: .leading).lineLimit(1).truncationMode(.middle)
                                Text(entry.task.title).font(.callout).multilineTextAlignment(.leading)
                                    .fixedSize(horizontal: false, vertical: true)
                                Spacer(minLength: 0)
                            }
                            .padding(.vertical, 4).contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        .help(entry.stream.title + " · " + (entry.task.blockerAction ?? ""))
                    }
                }
                .padding(.top, 6)
            } label: {
                HStack {
                    Text("Other items blocked on you")
                    Spacer()
                    Text("\(blocked.count)").monospacedDigit()
                }
                .font(.caption).foregroundStyle(.secondary)
            }
            .padding(.horizontal, 4).padding(.top, 4)
        }
    }

    private func streamLabel(_ id: String) -> some View {
        let stream = stream(id)
        return HStack(spacing: 5) {
            if let stream { Circle().fill(stream.status(pulls: pulls, in: streams).color).frame(width: 6, height: 6) }
            Text(stream?.title ?? id).lineLimit(1)
        }
    }

    private var activity: some View {
        let sorted = events.sorted { ($0.time, $0.id) > ($1.time, $1.id) }
        return VStack(alignment: .leading, spacing: 12) {
            SectionLabel("Decisions and activity")
                // Events count as read once this section has been on screen for two seconds.
                .task(id: events.map(\.id).max() ?? 0) {
                    unread.formUnion(events.filter { !$0.seen }.map(\.id))
                    try? await Task.sleep(for: .seconds(2))
                    guard !Task.isCancelled, (state?.unseen ?? 0) > 0 else { return }
                    await store.markSeen(bot.id, events: events)
                }
            if sorted.isEmpty {
                Text("No activity yet.").font(.callout).foregroundStyle(.secondary)
            }
            LazyVStack(alignment: .leading, spacing: 12) {
                ForEach(sorted) { event in
                    if event.id != sorted.first?.id { Divider() }
                    eventRow(event)
                }
            }
        }
    }

    private func eventRow(_ event: ManagerEvent) -> some View {
        let isUnread = !event.seen || unread.contains(event.id)
        return HStack(alignment: .firstTextBaseline, spacing: 8) {
            Circle().fill(isUnread ? Color.accentColor : Color.clear).frame(width: 7, height: 7)
                .accessibilityLabel("Unread").accessibilityHidden(!isUnread)
            VStack(alignment: .leading, spacing: 6) {
                botMarkdown(event.summary)
                HStack(spacing: 5) {
                    if !event.stream.isEmpty {
                        streamLabel(event.stream)
                        Text("·")
                    }
                    Text(managerAge(event.time)).fixedSize()
                }.font(.caption).foregroundStyle(.secondary)
                if !event.message.isEmpty {
                    Text("Told the agent: \(event.message)").font(.callout)
                        .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                }
                ForEach(Array(event.decisions.enumerated()), id: \.offset) { _, decision in
                    VStack(alignment: .leading, spacing: 3) {
                        Text(decision.decision).fontWeight(.semibold)
                        if !decision.why.isEmpty { Text(decision.why).foregroundStyle(.secondary) }
                        if !decision.undo.isEmpty { Text("To undo: \(decision.undo)") }
                    }
                    .font(.callout).padding(.leading, 10)
                    .overlay(alignment: .leading) { Rectangle().fill(.quaternary).frame(width: 2) }
                    .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
                }
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var terminal: some View {
        Group {
            if let socket, let appearance {
                StreamTerminal(streamID: "meridian-bot-\(bot.id)", appearance: appearance,
                               focusRequest: visible ? focusRequest : nil, socket: socket, visible: visible,
                               onDisconnect: {
                    self.socket = nil
                    terminalError = "\(bot.name) disconnected."
                })
            } else if let terminalError {
                VStack(spacing: 8) {
                    Text(terminalError).textSelection(.enabled)
                    Button("Reconnect") { launchID = UUID() }
                }
            } else {
                ProgressView("Opening Home Chat…")
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .task(id: launchID) {
            terminalError = nil
            do {
                let path = try await loadSocket(bot.id)
                guard !Task.isCancelled else { return }
                socket = path
            } catch {
                if !Task.isCancelled { terminalError = error.localizedDescription }
            }
        }
    }
}
