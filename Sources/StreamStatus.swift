import SwiftUI

/// What a workstream needs from the owner right now: the one status every view shows.
struct StreamStatus {
    /// In the order they apply: a stream shows the first one that fits.
    enum Kind: Int, CaseIterable {
        case completed, input, error, working, action, fixes, merge, review, draft, waiting, complete, idle
    }

    enum Target {
        case none
        case terminal(WorkstreamTerminal, Subagent?)
        case task(BeadsTask)
        case pull(URL)
    }

    let kind: Kind
    let label: String
    let help: String
    var target = Target.none
    /// The workstream the status belongs to: a sub-workstream's when a parent shows it.
    let streamID: String

    /// Orange always means the owner is needed.
    var needsOwner: Bool { [.input, .error, .action].contains(kind) }

    var color: Color {
        switch kind {
        case .input, .error, .action: return .orange
        case .working: return .blue
        case .fixes: return .indigo
        case .review: return .purple
        case .merge, .complete, .completed: return .green
        case .draft, .waiting, .idle: return .secondary
        }
    }

    /// Whether the status leads somewhere more specific than the workstream itself.
    var isLink: Bool {
        if case .none = target { return kind == .complete }
        return true
    }
}

extension BeadsTask {
    /// Whether a blocked task waits for the owner to act now. Agents record it in `waitingOn`. An older task counts
    /// only when its action opens with a clear instruction, so an unclear one never asks for the owner.
    var needsOwner: Bool {
        guard status == "blocked" else { return false }
        if let waitingOn, !waitingOn.isEmpty { return waitingOn == "owner" }
        let action = (unblockAction ?? "").trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return Self.instructions.contains { action.hasPrefix($0) }
    }

    private static let instructions = [
        "allow ", "answer ", "approve ", "choose ", "confirm ", "connect ", "decide ", "dismiss ", "either tell ",
        "enable ", "give ", "grant ", "in linear, ", "install ", "log in ", "on an iphone",
        "on the iphone", "open http", "plug ", "provide ", "reply ", "sign in ", "tell the agent ", "unlock ",
    ]
}

extension PullRequest {
    /// The status an unresolved pull request gives its workstream, or nil once it is merged or closed.
    var statusKind: StreamStatus.Kind? {
        guard state == "OPEN" || state == "DRAFT" else { return nil }
        let problems = attention ?? []
        let broken = (failed ?? 0) > 0 || problems.contains(PullAttention.mergeConflict.rawValue)
            || problems.contains(PullAttention.changesRequested.rawValue)
        // Only its author can fix a pull request; someone else's stays in review.
        if broken && viewerIsAuthor != false { return .fixes }
        if state == "DRAFT" { return .draft }
        guard approved == true else { return .review }
        guard !broken, mergeable == "MERGEABLE", let checks, finished == checks else { return .waiting }
        return .merge
    }
}

extension Stream {
    var pullRequestURLs: Set<URL> {
        var urls = Set(links.filter { $0.kind == "pr" }.map(\.url))
        if let url = pipeline?.phases.first(where: { $0.id == "pr" })?.url {
            urls.insert(url)
        }
        return urls
    }

    func allPullsResolved(in pulls: [String: PullRequest]) -> Bool {
        pullRequestURLs.allSatisfy { url in
            let state = pulls[url.absoluteString]?.state
            return state == "MERGED" || state == "CLOSED"
        }
    }

    private var isWorking: Bool {
        if agents.contains(where: { $0.state == .working }) || terminals.contains(where: { $0.state == .working }) { return true }
        // The bridge also says "Working" while findings wait to reach the agent, which can take hours. Nothing runs then.
        return state == .working && reviewHistory.first?.status != .changesRequested
    }

    /// All tasks are closed and every pull request is merged or closed.
    func readyToComplete(pulls: [String: PullRequest]) -> Bool {
        state != .done && !isWorking && waitingTerminal == nil
            && !tasks.isEmpty && tasks.allSatisfy { $0.status == "closed" } && allPullsResolved(in: pulls)
    }

    /// The live terminal, and subagent if it is one, that stopped for the owner. Questions come before errors.
    private var waitingTerminal: (terminal: WorkstreamTerminal, agent: Subagent?)? {
        let waiting = terminals.filter(\.live).compactMap { terminal -> (terminal: WorkstreamTerminal, agent: Subagent?)? in
            if terminal.state == .needsYou { return (terminal, nil) }
            return terminal.agents.first { $0.state == .needsYou }.map { (terminal, $0) }
        }
        return waiting.first { $0.agent != nil || $0.terminal.failed != true } ?? waiting.first
    }

    /// The stream's status. `rows` supplies its sub-workstreams, whose requests to the owner show on the parent too.
    func status(pulls: [String: PullRequest], in rows: [Stream] = []) -> StreamStatus {
        let own = ownStatus(pulls: pulls)
        guard own.kind != .completed else { return own }
        let requests = rows.listedChildren(of: id).map { $0.status(pulls: pulls, in: rows) }.filter(\.needsOwner)
        return requests.reduce(own) { $1.kind.rawValue < $0.kind.rawValue ? $1 : $0 }
    }

    private func ownStatus(pulls: [String: PullRequest]) -> StreamStatus {
        func make(_ kind: StreamStatus.Kind, _ label: String, _ help: String,
                  _ target: StreamStatus.Target = .none) -> StreamStatus {
            StreamStatus(kind: kind, label: label, help: help, target: target, streamID: id)
        }
        if state == .done { return make(.completed, "Completed", "This workstream is complete.") }
        if let (terminal, agent) = waitingTerminal {
            let name = agent?.title ?? terminal.title
            return agent == nil && terminal.failed == true
                ? make(.error, "Agent error", name + " stopped with an error. Open the conversation.", .terminal(terminal, nil))
                : make(.input, "Needs input", name + " is waiting for your input. Open the conversation.", .terminal(terminal, agent))
        }
        if isWorking { return make(.working, "Working", detail) }
        let blocked = tasks.filter { $0.status == "blocked" }
        if let task = blocked.first(where: \.needsOwner) {
            return make(.action, "Action needed", "See what “" + task.title + "” needs from you.", .task(task))
        }
        let open = pullRequestURLs.sorted { $0.absoluteString < $1.absoluteString }.compactMap { url in
            pulls[url.absoluteString]?.statusKind.map { (kind: $0, url: url) }
        }
        if let first = open.min(by: { $0.kind.rawValue < $1.kind.rawValue }) {
            let name = "Pull request #" + first.url.lastPathComponent
            switch first.kind {
            case .fixes: return make(.fixes, "PR needs fixes", name + " has requested changes, a conflict or failed checks.", .pull(first.url))
            case .merge: return make(.merge, "Ready to merge", name + " is approved and its checks passed.", .pull(first.url))
            case .review: return make(.review, "PR in review", name + " is waiting for review on GitHub.", .pull(first.url))
            case .draft: return make(.draft, "Draft PR", name + " is still a draft.", .pull(first.url))
            default: return make(.waiting, "Waiting", name + " is approved. GitHub has not cleared it to merge yet.", .pull(first.url))
            }
        }
        if let task = blocked.first {
            return make(.waiting, "Waiting", "See what “" + task.title + "” is waiting for.", .task(task))
        }
        if readyToComplete(pulls: pulls) {
            return make(.complete, "Ready to complete", "All tasks are done. Open the inspector to mark this workstream complete.")
        }
        if state == .offline || state == .queued { return make(.idle, state.word, detail) }
        return isQuestion && state == .review
            ? make(.idle, "Answered", "The answer is ready in the conversation.")
            : make(.idle, "Idle", "The agent has finished and is waiting for instructions.")
    }

    /// An agent at an empty prompt with nothing to do. Finished work, offline and queued streams stay visible.
    func isIdle(pulls: [String: PullRequest], in rows: [Stream] = []) -> Bool {
        state == .ready && status(pulls: pulls, in: rows).kind == .idle
    }
}
