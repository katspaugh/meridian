import SwiftUI

struct DashboardItem: Identifiable {
    enum Action {
        case reply(WorkstreamTerminal?, Subagent?)
        case unblock(BeadsTask)
        case review(WorkstreamTerminal?)
        case complete

        var priority: Int {
            switch self {
            case .reply: 0
            case .unblock: 1
            case .review: 2
            case .complete: 3
            }
        }
    }

    let stream: Stream
    let action: Action
    var id: String { stream.id }

    init?(_ stream: Stream) {
        guard stream.state != "Done" else { return nil }
        self.stream = stream
        let cue = stream.nextCue
        switch cue {
        case let .input(terminal, agent): action = .reply(terminal, agent)
        case let .blocked(task): action = .unblock(task)
        default:
            if stream.needsAttention {
                action = .reply(nil, nil)
            } else if stream.state == "Review" {
                action = .review(stream.terminals.first { $0.state == "Review" })
            } else if case .complete = cue {
                action = .complete
            } else {
                return nil
            }
        }
    }
}

extension Stream {
    var canCompleteFromDashboard: Bool {
        switch DashboardItem(self)?.action {
        case .complete: return true
        case .review:
            return tasks.allSatisfy { $0.status == "closed" } && !agents.contains { $0.state == "Working" }
        default: return false
        }
    }
}

struct ActivityDashboard: View {
    let streams: [Stream]
    let openConversation: (Stream, WorkstreamTerminal?, Subagent?) -> Void
    let openBlocker: (Stream, BeadsTask) -> Void
    let complete: (Stream) -> Void
    let newStream: () -> Void
    @State private var expandedReview: String?

    var body: some View {
        let items = streams.compactMap(DashboardItem.init).sorted { $0.action.priority < $1.action.priority }
        if streams.isEmpty {
            ContentUnavailableView {
                Label("No workstreams yet", systemImage: "list.bullet")
            } actions: {
                Button("New workstream…", action: newStream)
            }
        } else if items.isEmpty {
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
                    ForEach(items) { item in
                        Divider()
                        actionRow(item).padding(.vertical, 12)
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
                    if stream.canCompleteFromDashboard {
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
