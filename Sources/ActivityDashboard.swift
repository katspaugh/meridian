import SwiftUI

struct DashboardItem: Identifiable {
    enum Action {
        case reply(WorkstreamTerminal?, Subagent?)
        case unblock(BeadsTask)
        case pull(WorkstreamLink, String)
        case review(WorkstreamTerminal?)
        case complete

        var priority: Int {
            switch self {
            case .reply: 0
            case .unblock: 1
            case .pull: 2
            case .review: 3
            case .complete: 4
            }
        }
    }

    let stream: Stream
    let action: Action
    var id: String { stream.id }

    init?(_ stream: Stream, pulls: [String: PullRequest]) {
        guard stream.state != "Done" else { return nil }
        self.stream = stream
        let cue = stream.nextCue(pulls: pulls)
        if case let .input(terminal, agent) = cue {
            action = .reply(terminal, agent)
            return
        }
        let links = stream.links.filter { $0.kind == "pr" }
        let known = links.compactMap { pulls[$0.url.absoluteString] }
        let outstanding = known.filter { $0.state != "MERGED" && $0.state != "CLOSED" }
        let waiting = !outstanding.isEmpty && known.count == links.count && outstanding.allSatisfy { $0.waitingForReview == true }
        if let task = stream.tasks.first(where: { $0.status == "blocked" && !(waiting && $0.isReviewWait) }) {
            action = .unblock(task)
            return
        }
        if stream.state == "Needs you" {
            action = .reply(nil, nil)
            return
        }
        guard !waiting else { return nil }
        for link in links {
            guard let pr = pulls[link.url.absoluteString], pr.state == "OPEN" || pr.state == "DRAFT" else { continue }
            if pr.viewerIsAuthor == false && pr.attention?.contains("Review requested from you") != true { continue }
            if let reason = pr.attention?.first {
                action = .pull(link, reason)
                return
            }
            if (pr.failed ?? 0) > 0 {
                action = .pull(link, "Checks failed")
                return
            }
        }
        // A finished stream whose work is resolved is ready to complete, even with a reply to read.
        if case .complete = cue {
            action = .complete
        } else if stream.state == "Review" {
            action = .review(stream.terminals.first { $0.state == "Review" })
        } else {
            return nil
        }
    }
}

extension BeadsTask {
    // Older blockers only have a title. Use the recorded next step when one exists.
    var isReviewWait: Bool {
        let instruction = (unblockAction?.nonEmpty ?? title).trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        let passive = ["wait for ", "waiting for ", "await ", "awaiting ", "no action "].contains { instruction.hasPrefix($0) }
        let context = (title + " " + (blockedReason ?? "") + " " + instruction).lowercased()
        return passive && (context.contains("review") || context.contains("approval"))
    }
}

extension Stream {
    func canCompleteFromDashboard(pulls: [String: PullRequest]) -> Bool {
        switch DashboardItem(self, pulls: pulls)?.action {
        case .complete: return true
        case .review:
            return tasks.allSatisfy { $0.status == "closed" } && !agents.contains { $0.state == "Working" }
                && allPullsResolved(in: pulls)
        default: return false
        }
    }
}

extension DashboardItem {
    /// Everything except a finished workstream that only needs marking complete.
    var waitsOnYou: Bool {
        if case .complete = action { return false }
        return true
    }
}

struct ActivityDashboard: View {
    let streams: [Stream]
    let pulls: [String: PullRequest]
    let openConversation: (Stream, WorkstreamTerminal?, Subagent?) -> Void
    let openBlocker: (Stream, BeadsTask) -> Void
    let complete: ([Stream]) -> Void
    let reopen: ([Stream]) -> Void
    let newStream: () -> Void
    @State private var expandedReview: String?
    /// What the last Complete click finished, so it can be undone.
    @State private var lastCompleted: [Stream] = []
    @State private var project: String?
    @State private var chosen = Set<String>()

    private var active: [Stream] { streams.filter { $0.state != "Done" } }

    var body: some View {
        let items = active.compactMap { DashboardItem($0, pulls: pulls) }
        let listed = Set(items.map(\.id))
        let running = active.filter { !listed.contains($0.id) && $0.displayState == "Working" }
        let shown = listed.union(running.map(\.id))
        let inProject = { (stream: Stream) in project == nil || stream.projectPath == project }
        let waiting = items.filter { $0.waitsOnYou && inProject($0.stream) }
            .sorted { $0.action.priority < $1.action.priority }
        let ready = items.filter { !$0.waitsOnYou && inProject($0.stream) }.map(\.stream)
        let idle = active.filter { !shown.contains($0.id) && inProject($0) }.count
        if streams.isEmpty {
            ContentUnavailableView {
                Label("No workstreams yet", systemImage: "list.bullet")
            } actions: {
                Button("New workstream…", action: newStream)
            }
        } else {
            ScrollView {
                VStack(alignment: .leading, spacing: 32) {
                    filters(active.filter { shown.contains($0.id) })
                    VStack(alignment: .leading, spacing: 10) {
                        section("Waiting on you", count: waiting.count) {
                            if waiting.isEmpty {
                                Text("Nothing is waiting on you.").font(.callout).foregroundStyle(.secondary)
                                    .frame(maxWidth: .infinity, alignment: .leading).padding(16)
                            }
                            ForEach(Array(waiting.enumerated()), id: \.element.id) { index, item in
                                if index > 0 { Divider() }
                                waitingRow(item)
                            }
                        }
                        if !lastCompleted.isEmpty { undoLine }
                    }
                    if !ready.isEmpty {
                        readySection(ready)
                    }
                    if !running.filter(inProject).isEmpty || idle > 0 {
                        VStack(alignment: .leading, spacing: 12) {
                            let rows = running.filter(inProject)
                            if !rows.isEmpty {
                                section("In progress", count: rows.count) {
                                    ForEach(Array(rows.enumerated()), id: \.element.id) { index, stream in
                                        if index > 0 { Divider() }
                                        runningRow(stream)
                                    }
                                }
                            }
                            if idle > 0 {
                                Text("\(idle) idle \(idle == 1 ? "workstream" : "workstreams") hidden")
                                    .font(.caption).foregroundStyle(.secondary).padding(.horizontal, 4)
                            }
                        }
                    }
                }
                .padding(.horizontal, 32).padding(.top, 24).padding(.bottom, 56)
                .frame(maxWidth: 900)
                .frame(maxWidth: .infinity)
            }
            .background(Color(nsColor: .windowBackgroundColor))
            .onChange(of: ready.map(\.id)) { _, ids in chosen.formIntersection(ids) }
        }
    }

    @ViewBuilder private func filters(_ streams: [Stream]) -> some View {
        let projects = WorkstreamProject.group(streams)
        if projects.count > 1 {
            HStack(spacing: 6) {
                chip("All", count: streams.count, monospaced: false, selected: project == nil) { project = nil }
                ForEach(projects) { group in
                    chip(group.name, count: group.streams.count, monospaced: true, selected: project == group.id) {
                        project = project == group.id ? nil : group.id
                    }
                    .help(group.id)
                }
            }
        }
    }

    private func chip(_ title: String, count: Int, monospaced: Bool, selected: Bool,
                      action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 6) {
                Text(title).font(.system(size: 12, design: monospaced ? .monospaced : .default))
                Text("\(count)").font(.system(size: 12)).monospacedDigit().opacity(0.6)
            }
            .padding(.horizontal, 10).frame(height: 26)
            .foregroundStyle(selected ? Color(nsColor: .windowBackgroundColor) : Color.primary)
            .background(selected ? Color.primary : Color.clear, in: Capsule())
            .overlay(Capsule().strokeBorder(selected ? Color.clear : Color.primary.opacity(0.12)))
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }

    private func section<Content: View, Trailing: View>(_ title: String, count: Int,
                                                         @ViewBuilder trailing: () -> Trailing = { EmptyView() },
                                                         @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                SectionLabel(title, count: count)
                Spacer()
                trailing()
            }
            .padding(.horizontal, 4)
            VStack(alignment: .leading, spacing: 0) { content() }
                .background(Color.primary.opacity(0.025), in: RoundedRectangle(cornerRadius: 10))
                .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Color.primary.opacity(0.08)))
                .clipShape(RoundedRectangle(cornerRadius: 10))
        }
    }

    private func kind(_ item: DashboardItem) -> (label: String, color: Color) {
        switch item.action {
        case .reply: ("Needs reply", .orange)
        case .unblock: ("Blocked", .red)
        case let .pull(_, reason): (reason, reason == "Checks failed" ? .red : .orange)
        case .review: ("Reply ready", .purple)
        case .complete: ("Ready to complete", .green)
        }
    }

    private func open(_ item: DashboardItem) {
        switch item.action {
        case let .reply(terminal, agent): openConversation(item.stream, terminal, agent)
        case let .unblock(task): openBlocker(item.stream, task)
        case let .review(terminal): openConversation(item.stream, terminal, nil)
        default: openConversation(item.stream, nil, nil)
        }
    }

    @ViewBuilder private func waitingRow(_ item: DashboardItem) -> some View {
        let stream = item.stream
        let kind = kind(item)
        HStack(alignment: .top, spacing: 20) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 8) {
                    StatusDot(color: kind.color, size: 6)
                    Text(kind.label).fontWeight(.medium).foregroundStyle(kind.color)
                    Text("·").foregroundStyle(.tertiary)
                    Text(stream.projectName).font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary)
                    Text("·").foregroundStyle(.tertiary)
                    Text(stream.agentNames).foregroundStyle(.secondary)
                }
                .font(.system(size: 11.5)).lineLimit(1)
                Button { open(item) } label: {
                    Text(stream.title).font(.system(size: 13.5, weight: .medium)).multilineTextAlignment(.leading)
                }
                .buttonStyle(.plain)
                .help("Open workstream")
                switch item.action {
                case let .reply(terminal, agent):
                    if let agent { context(agent.title) }
                    detail(terminal?.detail.nonEmpty ?? stream.detail.nonEmpty ?? "Waiting for your input.", lines: 3)
                case let .unblock(task):
                    context(task.title)
                    if let nextStep = task.blockerAction { detail(nextStep, lines: nil) }
                case let .pull(link, _):
                    context(link.label)
                case let .review(terminal):
                    detail(terminal?.detail.nonEmpty ?? stream.detail.nonEmpty ?? "A reply is ready to review.",
                           lines: expandedReview == item.id ? nil : 2)
                case .complete:
                    EmptyView()
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            HStack(spacing: 6) {
                switch item.action {
                case let .reply(terminal, agent):
                    Button("Reply") { openConversation(stream, terminal, agent) }.buttonStyle(.borderedProminent)
                case let .unblock(task):
                    Button("Open blocker") { openBlocker(stream, task) }.buttonStyle(.borderedProminent)
                case let .pull(link, reason):
                    Link(reason == "Review requested from you" ? "Review PR" : "Open PR", destination: link.url)
                        .buttonStyle(.borderedProminent)
                case let .review(terminal):
                    if expandedReview == item.id {
                        Button("Open conversation") { openConversation(stream, terminal, nil) }.buttonStyle(.borderedProminent)
                        Button("Hide reply") { expandedReview = nil }
                    } else {
                        Button("Review reply") { expandedReview = item.id }.buttonStyle(.borderedProminent)
                    }
                    if stream.canCompleteFromDashboard(pulls: pulls) {
                        Button("Mark complete") { finish([stream]) }
                    }
                case .complete:
                    EmptyView()
                }
            }
            .controlSize(.small).padding(.top, 2)
        }
        .padding(.horizontal, 16).padding(.vertical, 14)
    }

    private func finish(_ streams: [Stream]) {
        let finishing = streams.filter { $0.canCompleteFromDashboard(pulls: pulls) }
        guard !finishing.isEmpty else { return }
        complete(finishing)
        lastCompleted = finishing
    }

    private var undoLine: some View {
        HStack(spacing: 8) {
            Text(lastCompleted.count == 1 ? "Completed: " + lastCompleted[0].title : "Completed \(lastCompleted.count) workstreams")
                .lineLimit(1).truncationMode(.tail)
            Button("Undo") {
                reopen(lastCompleted)
                lastCompleted = []
            }
            .buttonStyle(.plain).foregroundStyle(.primary)
            .help("Reopen what you just completed")
        }
        .font(.system(size: 12)).foregroundStyle(.secondary).padding(.horizontal, 4)
    }

    private func context(_ text: String) -> some View {
        Text(text).font(.system(size: 12)).foregroundStyle(.secondary).lineLimit(2)
    }

    private func detail(_ text: String, lines: Int?) -> some View {
        Text(text).font(.system(size: 12.5)).lineLimit(lines).frame(maxWidth: 560, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true).textSelection(.enabled)
    }

    private func readySection(_ ready: [Stream]) -> some View {
        let picked = ready.filter { chosen.contains($0.id) }
        return section("Ready to complete", count: ready.count, trailing: {
            Button(picked.isEmpty ? "Complete all \(ready.count)" : "Complete \(picked.count)") {
                finish(picked.isEmpty ? ready : picked)
                chosen.removeAll()
            }
            .controlSize(.small)
            .help("Mark these workstreams complete. Undo reopens them.")
        }) {
            ForEach(Array(ready.enumerated()), id: \.element.id) { index, stream in
                if index > 0 { Divider() }
                HStack(spacing: 12) {
                    Toggle(isOn: Binding(get: { chosen.contains(stream.id) }, set: { on in
                        if on { chosen.insert(stream.id) } else { chosen.remove(stream.id) }
                    })) {
                        Text(stream.title).lineLimit(1)
                    }
                    .toggleStyle(.checkbox)
                    Spacer(minLength: 8)
                    Button("Open") { openConversation(stream, nil, nil) }
                        .buttonStyle(.plain).font(.caption).foregroundStyle(.secondary)
                    Text(stream.projectName).font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary)
                }
                .padding(.horizontal, 16).padding(.vertical, 10)
            }
        }
    }

    private func runningRow(_ stream: Stream) -> some View {
        let done = stream.tasks.filter { $0.status == "closed" }.count
        let now = stream.terminals.first { $0.state == "Working" }?.nowText?.nonEmpty
        let tasks = stream.tasks.isEmpty ? nil : "\(done) of \(stream.tasks.count) tasks done"
        let note = [now, tasks].compactMap { $0 }.joined(separator: " · ")
        return Button { openConversation(stream, nil, nil) } label: {
            HStack(spacing: 12) {
                StatusDot(color: .blue, size: 6)
                VStack(alignment: .leading, spacing: 1) {
                    Text(stream.title).lineLimit(1)
                    if !note.isEmpty {
                        Text(note).font(.system(size: 12)).foregroundStyle(.secondary).lineLimit(1)
                    }
                }
                Spacer(minLength: 8)
                Text(stream.projectName).font(.system(size: 11, design: .monospaced)).foregroundStyle(.secondary)
            }
            .padding(.horizontal, 16).padding(.vertical, 10)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

private extension String {
    var nonEmpty: String? { isEmpty ? nil : self }
}
