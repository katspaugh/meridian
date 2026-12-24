// Generated from core/crates/proto/src/state.rs by `cargo run -p meridian-proto --bin generate`. Do not edit.

/// What a terminal, a subagent or a workstream is doing. `activity.state`, `agents.state` and
/// `codex_children.state` hold these words, and the bridge's rows carry them.
enum AgentState: Hashable, Sendable {
    /// Stopped for the owner: a question, a permission, an error or a limit. The reason says which.
    case needsYou
    /// Running a turn.
    case working
    /// At an empty prompt.
    case ready
    /// Finished a turn, with a reply to read.
    case review
    /// Its process is gone.
    case offline
    /// Registered, not started yet.
    case queued
    /// A question workstream's answer is ready.
    case answered
    /// A completed workstream.
    case done
    /// A subagent that ended.
    case finished
    /// A subagent known only from its record, which says nothing of its state.
    case recorded
    /// A word this version does not know, kept as it was written: a newer Meridian may have written it.
    case unknown(String)

    static let known: [AgentState] = [.needsYou, .working, .ready, .review, .offline, .queued, .answered, .done, .finished, .recorded]

    init(word: String) {
        switch word {
        case "Needs you": self = .needsYou
        case "Working": self = .working
        case "Ready": self = .ready
        case "Review": self = .review
        case "Offline": self = .offline
        case "Queued": self = .queued
        case "Answered": self = .answered
        case "Done": self = .done
        case "Finished": self = .finished
        case "Recorded": self = .recorded
        default: self = .unknown(word)
        }
    }

    var word: String {
        switch self {
        case .needsYou: return "Needs you"
        case .working: return "Working"
        case .ready: return "Ready"
        case .review: return "Review"
        case .offline: return "Offline"
        case .queued: return "Queued"
        case .answered: return "Answered"
        case .done: return "Done"
        case .finished: return "Finished"
        case .recorded: return "Recorded"
        case .unknown(let word): return word
        }
    }

    /// By word, so that `.unknown` of a known word equals that word's case.
    static func == (a: AgentState, b: AgentState) -> Bool { a.word == b.word }

    func hash(into hasher: inout Hasher) { hasher.combine(word) }
}

extension AgentState: Codable {
    init(from decoder: Decoder) throws {
        self.init(word: try decoder.singleValueContainer().decode(String.self))
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(word)
    }
}

/// Why a terminal needs the owner, or what Meridian does for it meanwhile. Stored in `activity_reasons`, and valid
/// only while the terminal's detail is still the one it was written with.
enum StateReason: String, Codable, CaseIterable, Hashable, Sendable {
    /// The agent asked something.
    case question = "question"
    /// The agent waits for permission to use a tool.
    case permission = "permission"
    /// The agent stopped with an error.
    case error = "error"
    /// The agent reached a usage limit.
    case limit = "limit"
    /// Meridian is judging the agent's request; the owner is not needed yet.
    case reviewing = "reviewing"
}

/// How far one reviewer of a workstream review got (`workstream_reviewers.status`), and the review's overall stage.
enum ReviewStatus: Hashable, Sendable {
    /// Waiting for its turn.
    case queued
    /// Running.
    case reviewing
    /// Found nothing to change.
    case passed
    /// Found something to change.
    case changesRequested
    /// Could not finish.
    case failed
    /// A stage only: a reviewer failed and none requested changes.
    case incomplete
    /// A stage only: a round whose findings an earlier version dropped (`workstream_reviews.delivered` 2).
    case previousRevision
    /// A word this version does not know, kept as it was written: a newer Meridian may have written it.
    case unknown(String)

    static let known: [ReviewStatus] = [.queued, .reviewing, .passed, .changesRequested, .failed, .incomplete, .previousRevision]

    init(word: String) {
        switch word {
        case "Queued": self = .queued
        case "Reviewing": self = .reviewing
        case "Passed": self = .passed
        case "Changes requested": self = .changesRequested
        case "Failed": self = .failed
        case "Incomplete": self = .incomplete
        case "Previous revision": self = .previousRevision
        default: self = .unknown(word)
        }
    }

    var word: String {
        switch self {
        case .queued: return "Queued"
        case .reviewing: return "Reviewing"
        case .passed: return "Passed"
        case .changesRequested: return "Changes requested"
        case .failed: return "Failed"
        case .incomplete: return "Incomplete"
        case .previousRevision: return "Previous revision"
        case .unknown(let word): return word
        }
    }

    /// By word, so that `.unknown` of a known word equals that word's case.
    static func == (a: ReviewStatus, b: ReviewStatus) -> Bool { a.word == b.word }

    func hash(into hasher: inout Hasher) { hasher.combine(word) }
}

extension ReviewStatus: Codable {
    init(from decoder: Decoder) throws {
        self.init(word: try decoder.singleValueContainer().decode(String.self))
    }

    func encode(to encoder: Encoder) throws {
        var container = encoder.singleValueContainer()
        try container.encode(word)
    }
}

/// What a pull request needs from its author, as the bridge reads it from GitHub.
enum PullAttention: String, Codable, CaseIterable, Hashable, Sendable {
    /// A reviewer requested changes.
    case changesRequested = "Changes requested"
    /// It no longer merges cleanly.
    case mergeConflict = "Merge conflict"
}
