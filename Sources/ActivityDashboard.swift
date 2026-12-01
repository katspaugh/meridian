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
        if stream.state == "Review" {
            action = .review(stream.terminals.first { $0.state == "Review" })
        } else if case .complete = cue {
            action = .complete
        } else {
            return nil
        }
    }
}

private extension BeadsTask {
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

private struct DashboardProject: Identifiable {
    let project: WorkstreamProject
    let items: [DashboardItem]
    var id: String { project.id }

    init?(_ project: WorkstreamProject, pulls: [String: PullRequest]) {
        self.project = project
        items = project.streams.compactMap { DashboardItem($0, pulls: pulls) }
            .sorted { $0.action.priority < $1.action.priority }
        if items.isEmpty { return nil }
    }
}

struct ActivityDashboard: View {
    let streams: [Stream]
    let pulls: [String: PullRequest]
    let openConversation: (Stream, WorkstreamTerminal?, Subagent?) -> Void
    let openBlocker: (Stream, BeadsTask) -> Void
    let complete: (Stream) -> Void
    let newStream: () -> Void
    @State private var expandedReview: String?
    @State private var expandedProjects = Set<String>()
    @State private var showingAll = Set<String>()

    var body: some View {
        let projects = WorkstreamProject.group(streams).compactMap { DashboardProject($0, pulls: pulls) }
        if streams.isEmpty {
            ContentUnavailableView {
                Label("No workstreams yet", systemImage: "list.bullet")
            } actions: {
                Button("New workstream…", action: newStream)
            }
        } else if projects.isEmpty {
            let working = streams.filter { $0.state == "Working" }.count
            ContentUnavailableView {
                Label("No workstreams need your attention", systemImage: "checkmark.circle")
            } description: {
                if working > 0 {
                    Text("\(working) \(working == 1 ? "workstream is" : "workstreams are") running.")
                }
            }
        } else {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    Text("Needs your attention").font(.title2.bold()).padding(.bottom, 12)
                    ForEach(projects) { group in
                        Divider()
                        DisclosureGroup(isExpanded: Binding(
                            get: { expandedProjects.contains(group.id) },
                            set: { open in
                                if open { expandedProjects.insert(group.id) }
                                else {
                                    expandedProjects.remove(group.id)
                                    showingAll.remove(group.id)
                                }
                            }
                        )) {
                            let limit = showingAll.contains(group.id) ? group.items.count : 3
                            ForEach(group.items.prefix(limit)) { item in
                                Divider()
                                actionRow(item).padding(.vertical, 8)
                            }
                            if group.items.count > limit {
                                Button("Show \(group.items.count - limit) more") { showingAll.insert(group.id) }
                                    .padding(.vertical, 6)
                            }
                        } label: {
                            HStack {
                                Text(group.project.name).font(.headline)
                                Spacer()
                                Text("\(group.items.count)").monospacedDigit().foregroundStyle(.secondary)
                            }
                            .help(group.id)
                        }
                        .padding(.vertical, 8)
                    }
                }
                .padding(20)
                .frame(maxWidth: 880)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .background(Color(nsColor: .windowBackgroundColor))
        }
    }

    @ViewBuilder private func actionRow(_ item: DashboardItem) -> some View {
        let stream = item.stream
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text(stream.title).font(.headline)
                switch item.action {
                case let .reply(terminal, agent):
                    Text(agent.map { "\($0.title) needs input." } ?? terminal?.detail.nonEmpty ?? stream.detail.nonEmpty ?? "Waiting for your input.")
                        .font(.callout).foregroundStyle(.secondary).lineLimit(2)
                case let .unblock(task):
                    Text(task.title).font(.callout)
                    if let nextStep = task.blockerAction {
                        Text(nextStep).font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
                    }
                case let .pull(link, reason):
                    Text("\(link.label) · \(reason)").font(.callout).foregroundStyle(.secondary)
                case let .review(terminal):
                    if expandedReview != item.id {
                        Text(terminal?.detail.nonEmpty ?? stream.detail.nonEmpty ?? "A reply is ready to review.")
                            .font(.callout).foregroundStyle(.secondary).lineLimit(1)
                    }
                case .complete:
                    Text("All tasks are complete.").font(.callout).foregroundStyle(.secondary)
                }
            }
            Spacer(minLength: 4)
            switch item.action {
            case let .reply(terminal, agent):
                Button("Reply") { openConversation(stream, terminal, agent) }
            case let .unblock(task):
                Button("Open blocker") { openBlocker(stream, task) }
            case let .pull(link, reason):
                Link(reason == "Review requested from you" ? "Review PR" : "Open PR", destination: link.url)
                    .buttonStyle(.bordered)
            case .review:
                Button(expandedReview == item.id ? "Hide reply" : "Review reply") {
                    expandedReview = expandedReview == item.id ? nil : item.id
                }
            case .complete:
                Button("Mark complete") { complete(stream) }
            }
        }
        if case let .review(terminal) = item.action, expandedReview == item.id {
            VStack(alignment: .leading, spacing: 10) {
                Text(terminal?.detail.nonEmpty ?? stream.detail.nonEmpty ?? "Open the conversation to read the reply.")
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                HStack {
                    Button("Open conversation") { openConversation(stream, terminal, nil) }
                    if stream.canCompleteFromDashboard(pulls: pulls) {
                        Button("Mark complete") { complete(stream) }
                    }
                }
            }
            .padding(.bottom, 8)
        }
    }
}

private extension String {
    var nonEmpty: String? { isEmpty ? nil : self }
}
