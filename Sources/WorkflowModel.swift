import SwiftUI

/// The fixed stages of the Workflow graph. Each opens its own panel.
enum WorkflowNode: String, CaseIterable, Identifiable {
    case newWorkstream, scout, reviewBuddy, implement, review, merged, askQuestion, researcher, answered, retro, standingRules
    var id: String { rawValue }

    var title: String {
        switch self {
        case .newWorkstream: "New workstream"
        case .scout: "Scout"
        case .reviewBuddy: "Review buddy"
        case .implement: "Implement"
        case .review: "Review"
        case .merged: "Merged"
        case .askQuestion: "Ask a question"
        case .researcher: "Researcher"
        case .answered: "Answered"
        case .retro: "Retro"
        case .standingRules: "Standing rules"
        }
    }

    var kind: String {
        switch self {
        case .newWorkstream, .scout, .reviewBuddy, .askQuestion: "Intake"
        case .implement, .researcher: "Work"
        case .review: "Review"
        case .merged, .answered: "Done"
        case .retro: "Retro"
        case .standingRules: "Rules"
        }
    }

    /// The bot whose switch turns this stage on or off.
    var bot: String? {
        switch self {
        case .scout: "scout"
        case .reviewBuddy: "reviews"
        case .retro: "retro"
        default: nil
        }
    }
}

enum WorkflowPeriod: String, CaseIterable, Identifiable {
    case week = "7d", month = "30d", all
    var id: String { rawValue }
    var title: String {
        switch self {
        case .week: "7 days"
        case .month: "30 days"
        case .all: "All"
        }
    }
    var caption: String {
        switch self {
        case .week: "Last 7 days"
        case .month: "Last 30 days"
        case .all: "All time"
        }
    }
}

/// The `workflow-summary` document.
struct WorkflowSummary: Decodable, Equatable {
    struct Project: Decodable, Hashable, Identifiable {
        let key, label: String
        var id: String { key }
    }
    struct Intake: Decodable, Equatable {
        let manual, scout, reviewBuddy, question: Int
        enum CodingKeys: String, CodingKey { case manual, scout, question, reviewBuddy = "review_buddy" }
    }
    struct Bucket: Decodable, Equatable {
        let episodes, firstPass: Int
        enum CodingKeys: String, CodingKey { case episodes, firstPass = "first_pass" }
        var rate: Double? { episodes > 0 ? Double(firstPass) / Double(episodes) : nil }
    }
    struct Implement: Decodable, Equatable {
        let handoffs: Int
        let byProvider, byModel: [String: Bucket]
        enum CodingKeys: String, CodingKey { case handoffs, byProvider = "by_provider", byModel = "by_model" }
    }
    struct Review: Decodable, Equatable {
        let rounds, incomplete, episodes, firstPass, disagreements, changesRequested: Int
        let firstPassRate: Double?
        let roundsToPass: Double
        enum CodingKeys: String, CodingKey {
            case rounds, incomplete, episodes, disagreements
            case firstPass = "first_pass", changesRequested = "changes_requested"
            case firstPassRate = "first_pass_rate", roundsToPass = "rounds_to_pass"
        }
    }
    struct Questions: Decodable, Equatable { let asked, answered, built: Int }
    struct Scout: Decodable, Equatable { let resumed, delivered: Int }

    let period, project, headline: String
    let projects: [Project]
    let intake: Intake
    let implement: Implement
    let review: Review
    let merged: Int
    let questions: Questions
    let scout: Scout?
}

struct RetroEvidence: Codable, Hashable {
    let stream: String
    let review: Int
}

struct RetroProposal: Decodable, Identifiable, Equatable {
    let id: Int
    let kind, project, label, text, rationale, base, status: String
    let evidence: [RetroEvidence]
    let created: Double
    var isRule: Bool { kind == "project_rule" }
}

/// The `retro-state` document.
struct RetroState: Decodable, Equatable {
    struct Counts: Decodable, Equatable { let proposed, accepted, rejected: Int }
    let enabled: Bool
    let schedule: String
    let threshold: Int
    let lastRun: Double?
    let error: String
    let counts: Counts
    let pending: [RetroProposal]
    enum CodingKeys: String, CodingKey {
        case enabled, schedule, threshold, error, counts, pending
        case lastRun = "last_run"
    }
}

/// One entry of `rules-list`.
struct ProjectRules: Decodable, Identifiable, Equatable {
    let project, label: String
    let rules: [String]
    let chars: Int
    let overLimit: Bool
    var id: String { project }
    enum CodingKeys: String, CodingKey { case project, label, rules, chars, overLimit = "over_limit" }
}

/// `reviewer-settings` as read and as saved.
struct ReviewerSettings: Decodable, Equatable {
    let enabled: [String]
    let instructions: String
}

struct ReviewerSettingsPayload: Encodable, Equatable {
    var enabled: [String]? = nil
    var instructions: String? = nil
    var previousInstructions: String? = nil
}

/// `review-requests`: the GitHub scope and the repository → checkout map in manager/config.json.
struct ReviewRequestSettings: Codable, Equatable {
    var githubRepositories: [String]?
    var reviewRequests: [String: String]
    enum CodingKeys: String, CodingKey { case githubRepositories = "github_repositories", reviewRequests = "review_requests" }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        // null clears the scope, so it is always sent.
        try container.encode(githubRepositories, forKey: .githubRepositories)
        try container.encode(reviewRequests, forKey: .reviewRequests)
    }
}

/// `researcher-settings`: the default question agent and the Researcher instructions.
struct ResearcherSettings: Decodable, Equatable {
    let questionProvider, researcherPrompt: String
    enum CodingKeys: String, CodingKey { case questionProvider = "question_provider", researcherPrompt = "researcher_prompt" }
}

/// Saves only the fields it names. An empty prompt restores the default instructions.
struct ResearcherSettingsPayload: Encodable, Equatable {
    var questionProvider: String? = nil
    var researcherPrompt: String? = nil
    enum CodingKeys: String, CodingKey { case questionProvider = "question_provider", researcherPrompt = "researcher_prompt" }
}

struct RetroSettingsPayload: Encodable, Equatable {
    var schedule: String? = nil
    var threshold: Int? = nil
}

struct RulesSavePayload: Encodable, Equatable {
    let rules: [String]
    let previousRules: [String]
}

/// A line diff for the Reviewer-instructions sheet.
struct LineDiff: Equatable {
    enum Kind { case same, added, removed }
    struct Line: Equatable { let kind: Kind; let text: String }
    let lines: [Line]

    init(from old: String, to new: String) {
        let before = old.components(separatedBy: "\n"), after = new.components(separatedBy: "\n")
        let changes = after.difference(from: before)
        var removed = Set<Int>(), inserted = Set<Int>()
        for change in changes {
            switch change {
            case let .remove(offset, _, _): removed.insert(offset)
            case let .insert(offset, _, _): inserted.insert(offset)
            }
        }
        var result = [Line](), i = 0, j = 0
        while i < before.count || j < after.count {
            if i < before.count, removed.contains(i) {
                result.append(Line(kind: .removed, text: before[i])); i += 1
            } else if j < after.count, inserted.contains(j) {
                result.append(Line(kind: .added, text: after[j])); j += 1
            } else {
                if j < after.count { result.append(Line(kind: .same, text: after[j])) }
                i += 1; j += 1
            }
        }
        lines = result
    }
}

/// Loads the Workflow documents through the bridge. Owner changes go through the same bridge from the app,
/// which is the only caller Python accepts them from.
@MainActor final class WorkflowStore: ObservableObject {
    @Published var period = WorkflowPeriod.month
    @Published var project = "all"
    @Published private(set) var summary: WorkflowSummary?
    @Published private(set) var retro: RetroState?
    @Published private(set) var rules: [ProjectRules] = []
    @Published private(set) var reviewer: ReviewerSettings?
    @Published private(set) var requests: ReviewRequestSettings?
    @Published private(set) var researcher: ResearcherSettings?
    /// The sidebar subtitle: the last 30 days across every project.
    @Published private(set) var headline: String?
    @Published private(set) var loadError: String?
    @Published private(set) var loading = false
    /// Whether the Workflow pane is on screen, so the regular tick keeps its numbers fresh.
    var visible = false
    private var loadID = 0
    private var inFlight = false
    private var lastLoad = Date.distantPast
    private var lastHeadline = Date.distantPast
    private var lastRetro = Date.distantPast
    private var headlineRunning = false
    /// Owner saves in progress and finished. A read that overlapped a save may predate it, so it is dropped.
    private var savesInFlight = 0
    private var savesDone = 0
    private var reloadAfterSaves = false
    /// Where a read starts: nil while a save runs, so that read is never shown.
    private var readMark: Int? { savesInFlight == 0 ? savesDone : nil }
    private func fresh(_ mark: Int?) -> Bool { mark != nil && mark == savesDone && savesInFlight == 0 }

    nonisolated static func decode<T: Decodable>(_ type: T.Type, _ data: Data) throws -> T {
        try JSONDecoder().decode(type, from: data)
    }

    /// Reads with an empty stdin, so a bridge action that saves on JSON input only ever reads here.
    private func read<T: Decodable>(_ type: T.Type, _ args: [String]) async throws -> T {
        try Self.decode(type, try await Bridge.run(args, input: Data()))
    }

    /// Reloads everything the pane shows. A newer load wins over an older one still running.
    func load() async {
        loadID += 1
        let id = loadID
        inFlight = true
        loading = summary == nil
        defer { if id == loadID { inFlight = false; loading = false } }
        let period = period.rawValue, project = project
        let mark = readMark
        do {
            async let summary = read(WorkflowSummary.self, ["workflow-summary", period, project])
            async let retro = read(RetroState.self, ["retro-state"])
            async let rules = read([ProjectRules].self, ["rules-list", project])
            async let reviewer = read(ReviewerSettings.self, ["reviewer-settings"])
            async let requests = read(ReviewRequestSettings.self, ["review-requests"])
            async let researcher = read(ResearcherSettings.self, ["researcher-settings"])
            let loaded = try await (summary, retro, rules, reviewer, requests, researcher)
            guard id == loadID else { return }
            guard fresh(mark) else {
                // A toggle or decision landed meanwhile; these reads may show it undone, so read again after it.
                if savesInFlight > 0 { reloadAfterSaves = true } else { await load() }
                return
            }
            self.summary = loaded.0
            self.retro = loaded.1
            self.rules = loaded.2
            self.reviewer = loaded.3
            self.requests = loaded.4
            self.researcher = loaded.5
            if period == WorkflowPeriod.month.rawValue && project == "all" {
                headline = loaded.0.headline
                lastHeadline = Date()
            }
            lastLoad = Date()
            lastRetro = Date()
            loadError = nil
        } catch {
            if id == loadID { loadError = Self.message(error) }
        }
    }

    /// Called on the app's refresh tick. The summary reads all of Beads, so it is refreshed far less often.
    func tick() async {
        let now = Date()
        if visible && !inFlight && now.timeIntervalSince(lastLoad) >= 30 {
            await load()
            return
        }
        if !headlineRunning && now.timeIntervalSince(lastHeadline) >= 300 {
            headlineRunning = true
            defer { headlineRunning = false }
            lastHeadline = now
            if let data = try? await read(WorkflowSummary.self, ["workflow-summary", "30d", "all"]) {
                headline = data.headline
            }
        }
        if now.timeIntervalSince(lastRetro) >= 15 {
            await refreshRetro()
        }
    }

    func refreshRetro() async {
        lastRetro = Date()
        let mark = readMark
        if let state = try? await read(RetroState.self, ["retro-state"]), fresh(mark) { retro = state }
    }

    func refreshRules() async throws {
        let mark = readMark
        let loaded = try await read([ProjectRules].self, ["rules-list", project])
        if fresh(mark) { rules = loaded }
    }

    /// Runs an owner save. Reads made inside it come after the write, so they are always shown.
    private func change<T>(_ body: () async throws -> T) async rethrows -> T {
        savesInFlight += 1
        defer {
            savesInFlight -= 1
            savesDone += 1
            if savesInFlight == 0 && reloadAfterSaves {
                reloadAfterSaves = false
                Task { await load() }
            }
        }
        return try await body()
    }

    // MARK: Owner changes

    func saveReviewer(_ payload: ReviewerSettingsPayload) async throws {
        try await change {
            let data = try await Bridge.run(["reviewer-settings"], input: try JSONEncoder().encode(payload))
            reviewer = try Self.decode(ReviewerSettings.self, data)
        }
    }

    func saveRequests(_ settings: ReviewRequestSettings) async throws {
        try await change {
            let data = try await Bridge.run(["review-requests"], input: try JSONEncoder().encode(settings))
            requests = try Self.decode(ReviewRequestSettings.self, data)
        }
    }

    func saveResearcher(_ payload: ResearcherSettingsPayload) async throws {
        try await change {
            let data = try await Bridge.run(["researcher-settings"], input: try JSONEncoder().encode(payload))
            researcher = try Self.decode(ResearcherSettings.self, data)
        }
    }

    func saveRetro(_ payload: RetroSettingsPayload) async throws {
        try await change {
            let data = try await Bridge.run(["retro-settings"], input: try JSONEncoder().encode(payload))
            retro = try Self.decode(RetroState.self, data)
        }
    }

    func saveRules(_ project: String, rules: [String], previous: [String]) async throws {
        try await change {
            let payload = RulesSavePayload(rules: rules, previousRules: previous)
            _ = try await Bridge.run(["rules-save", project], input: try JSONEncoder().encode(payload))
            self.rules = try await read([ProjectRules].self, ["rules-list", self.project])
        }
    }

    func decide(_ proposal: RetroProposal, apply: Bool) async throws {
        try await change {
            do {
                let data = try await Bridge.run(["retro-decide", String(proposal.id), apply ? "apply" : "no"], input: Data())
                retro = try Self.decode(RetroState.self, data)
            } catch {
                // A refused Apply leaves the proposal pending; show the latest state with the message.
                if let state = try? await read(RetroState.self, ["retro-state"]) { retro = state }
                throw error
            }
            if let loaded = try? await read([ProjectRules].self, ["rules-list", project]) { rules = loaded }
            if proposal.kind == "reviewer_instructions",
               let loaded = try? await read(ReviewerSettings.self, ["reviewer-settings"]) {
                reviewer = loaded
            }
        }
    }

    static func message(_ error: Error) -> String {
        error.localizedDescription.trimmingCharacters(in: .whitespacesAndNewlines)
    }
}
