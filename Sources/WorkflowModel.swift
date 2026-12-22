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

/// When a standing rule reaches an agent. A rule without a scope is there from the start of every session.
struct RuleScope: Codable, Hashable {
    enum Phase: String, Codable, CaseIterable { case always, tool, handoff }
    var paths: [String] = []
    var commands: [String] = []
    var phase: Phase

    var summary: String {
        if phase == .handoff { return "At handoff" }
        let touched = paths.isEmpty ? nil : "touching " + paths.joined(separator: ", ")
        let run = commands.isEmpty ? nil : "running " + commands.joined(separator: ", ")
        let when = [touched, run].compactMap { $0 }
        return when.isEmpty ? "With the first tool call" : "When " + when.joined(separator: " or ")
    }
}

/// One standing rule. The bridge reads and writes a rule without a scope as plain text.
struct StandingRule: Codable, Hashable, ExpressibleByStringLiteral {
    var text: String
    var scope: RuleScope?
    private enum CodingKeys: String, CodingKey { case text }

    init(text: String, scope: RuleScope? = nil) {
        self.text = text
        self.scope = scope
    }

    init(stringLiteral value: String) { self.init(text: value) }

    init(from decoder: Decoder) throws {
        if let text = try? decoder.singleValueContainer().decode(String.self) {
            self.init(text: text)
        } else {
            self.init(text: try decoder.container(keyedBy: CodingKeys.self).decode(String.self, forKey: .text),
                      scope: try RuleScope(from: decoder))
        }
    }

    func encode(to encoder: Encoder) throws {
        if let scope {
            var container = encoder.container(keyedBy: CodingKeys.self)
            try container.encode(text, forKey: .text)
            try scope.encode(to: encoder)
        } else {
            var container = encoder.singleValueContainer()
            try container.encode(text)
        }
    }
}

/// A scope being edited, with one pattern per line. Changing the phase keeps the patterns typed so far.
struct ScopeDraft: Equatable {
    var phase = RuleScope.Phase.always
    var paths = ""
    var commands = ""

    init(_ scope: RuleScope? = nil) {
        guard let scope else { return }
        phase = scope.phase
        paths = scope.paths.joined(separator: "\n")
        commands = scope.commands.joined(separator: "\n")
    }

    var scope: RuleScope? {
        switch phase {
        case .always: nil
        case .tool: RuleScope(paths: Self.lines(paths), commands: Self.lines(commands), phase: .tool)
        case .handoff: RuleScope(phase: .handoff)
        }
    }

    private static func lines(_ text: String) -> [String] {
        text.components(separatedBy: .newlines).map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }
}

struct RetroEvidence: Codable, Hashable {
    let stream: String
    let review: Int
    /// "success" for a workstream that passed review by round 2 and was merged; absent for findings and blockers.
    var kind: String? = nil
}

struct RetroProposal: Decodable, Identifiable, Equatable {
    let id: Int
    let kind, project, label, text, rationale, base, status: String
    let evidence: [RetroEvidence]
    let created: Double
    /// The rule's scope; absent when it always applies.
    var triggers: RuleScope? = nil
    var isRule: Bool { kind == "project_rule" }

    /// Whether the Standing rules panel shows it under a project filter. Reviewer proposals belong to every project.
    func shown(in project: String) -> Bool { project == "all" || self.project.isEmpty || self.project == project }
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
    let rules: [StandingRule]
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
    let rules: [StandingRule]
    let previousRules: [StandingRule]
}

/// The scope the owner saves a proposed rule with. It is always sent: null makes the rule always apply.
struct RetroDecisionPayload: Encodable, Equatable {
    let triggers: RuleScope?
    enum CodingKeys: String, CodingKey { case triggers }

    func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(triggers, forKey: .triggers)
    }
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

/// One edit or delete of a project's standing rules. Each keeps the rules it began from: the bridge refuses a save
/// against newer rules, so a reload underneath can't overwrite a different rule at the same index. Only one runs
/// at a time, so starting a delete can neither replace an open edit's base nor discard its draft.
struct RulesEdit: Equatable {
    private(set) var editing: Int?
    private(set) var deleting: Int?
    private(set) var editBase: [StandingRule] = []
    private(set) var deleteBase: [StandingRule] = []

    var idle: Bool { editing == nil && deleting == nil }

    mutating func beginEdit(_ index: Int, rules: [StandingRule]) {
        guard idle, rules.indices.contains(index) else { return }
        editing = index
        editBase = rules
    }

    mutating func beginDelete(_ index: Int, rules: [StandingRule]) {
        guard idle, rules.indices.contains(index) else { return }
        deleting = index
        deleteBase = rules
    }

    /// The rules to save for the open edit, and the rules it began from.
    func edited(_ draft: String, scope: RuleScope? = nil) -> (rules: [StandingRule], previous: [StandingRule])? {
        guard let editing, editBase.indices.contains(editing) else { return nil }
        var rules = editBase
        rules[editing] = StandingRule(text: draft, scope: scope)
        return (rules, editBase)
    }

    /// The rules to save for the pending delete, and the rules it began from.
    func deleted() -> (rules: [StandingRule], previous: [StandingRule])? {
        guard let deleting, deleteBase.indices.contains(deleting) else { return nil }
        return (deleteBase.enumerated().filter { $0.offset != deleting }.map(\.element), deleteBase)
    }

    mutating func endEdit() { editing = nil; editBase = [] }

    /// Ends an edit or delete whose row is gone after the rules changed outside the panel. A kept edit would
    /// otherwise disable every row with no Cancel button to reach.
    mutating func fit(_ count: Int) {
        if let editing, editing >= count { endEdit() }
        if let deleting, deleting >= count { endDelete() }
    }
    mutating func endDelete() { deleting = nil; deleteBase = [] }
}

/// Edited instructions not yet saved. `base` is the text the edit started from, which the Reviewer save sends
/// so the bridge refuses it when the instructions changed meanwhile.
struct InstructionsDraft: Equatable {
    private(set) var text: String?
    private(set) var base: String?

    func shown(_ current: String) -> String { text ?? current }

    /// Typing back to the starting text drops the draft, so the panel follows later changes to the instructions.
    mutating func type(_ value: String, current: String) {
        let start = text == nil ? current : (base ?? current)
        if value == start { clear() } else { base = start; text = value }
    }

    /// The text to save and the text it started from, when it differs from that start.
    func change(_ current: String) -> (text: String, previous: String)? {
        guard let text, text != (base ?? current) else { return nil }
        return (text, base ?? current)
    }

    mutating func clear() { text = nil; base = nil }
}

/// One repository → checkout row in the Review buddy panel.
struct ReviewRequestRow: Identifiable, Equatable {
    /// Saved rows are named by their repository, so the first keystroke keeps the field focused.
    var id = UUID().uuidString
    var repo: String
    var folder: String
}

/// Unsaved Review buddy settings.
struct ReviewRequestsDraft: Equatable {
    var rows: [ReviewRequestRow]
    var limit: Bool
    var scope: String

    init(_ settings: ReviewRequestSettings) {
        rows = settings.reviewRequests.sorted { $0.key.lowercased() < $1.key.lowercased() }
            .map { ReviewRequestRow(id: "saved " + $0.key, repo: $0.key, folder: $0.value) }
        limit = settings.githubRepositories != nil
        scope = (settings.githubRepositories ?? []).joined(separator: "\n")
    }
}

/// An open rule edit or delete, with the text typed so far.
struct RuleDraft: Equatable {
    var edit = RulesEdit()
    var text = ""
    var scope = ScopeDraft()
}

/// Unsaved panel edits. The panel is rebuilt whenever it closes or shows another node, so its edits live here,
/// for as long as the app runs, and a background click never throws typed text away.
@MainActor final class WorkflowDrafts: ObservableObject {
    @Published var reviewer = InstructionsDraft()
    @Published var researcher = InstructionsDraft()
    @Published var requests: ReviewRequestsDraft?
    @Published var rules: [String: RuleDraft] = [:]
    /// Scopes changed on Retro's proposal cards, by proposal.
    @Published var proposals: [Int: ScopeDraft] = [:]
}

/// Whether Retro's Run now button can be pressed. The switch writes through ManagerStore, so its state comes
/// from there; retro-state only fills in before the bot list has loaded.
func retroRunNowEnabled(running: Bool, switchPending: Bool, botEnabled: Bool?, retroEnabled: Bool) -> Bool {
    !running && !switchPending && (botEnabled ?? retroEnabled)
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
    let drafts = WorkflowDrafts()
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

    /// Runs a bridge action. Tests stand in for the bridge here.
    private let bridge: (_ args: [String], _ input: Data) async throws -> Data

    init(bridge: @escaping (_ args: [String], _ input: Data) async throws -> Data = { try await Bridge.run($0, input: $1) }) {
        self.bridge = bridge
    }

    nonisolated static func decode<T: Decodable>(_ type: T.Type, _ data: Data) throws -> T {
        try JSONDecoder().decode(type, from: data)
    }

    /// Reads with an empty stdin, so a bridge action that saves on JSON input only ever reads here.
    private func read<T: Decodable>(_ type: T.Type, _ args: [String]) async throws -> T {
        try Self.decode(type, try await bridge(args, Data()))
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
            // A failing read waits for the regular interval too, rather than retrying the full load every tick.
            if id == loadID { loadError = Self.message(error); lastLoad = Date() }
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
            let data = try await bridge(["reviewer-settings"], try JSONEncoder().encode(payload))
            reviewer = try Self.decode(ReviewerSettings.self, data)
        }
    }

    func saveRequests(_ settings: ReviewRequestSettings) async throws {
        try await change {
            let data = try await bridge(["review-requests"], try JSONEncoder().encode(settings))
            requests = try Self.decode(ReviewRequestSettings.self, data)
        }
    }

    func saveResearcher(_ payload: ResearcherSettingsPayload) async throws {
        try await change {
            let data = try await bridge(["researcher-settings"], try JSONEncoder().encode(payload))
            researcher = try Self.decode(ResearcherSettings.self, data)
        }
    }

    func saveRetro(_ payload: RetroSettingsPayload) async throws {
        try await change {
            let data = try await bridge(["retro-settings"], try JSONEncoder().encode(payload))
            retro = try Self.decode(RetroState.self, data)
        }
    }

    func saveRules(_ project: String, rules: [StandingRule], previous: [StandingRule]) async throws {
        try await change {
            let payload = RulesSavePayload(rules: rules, previousRules: previous)
            _ = try await bridge(["rules-save", project], try JSONEncoder().encode(payload))
            self.rules = try await read([ProjectRules].self, ["rules-list", self.project])
        }
    }

    /// `scope` is the one shown on a proposed rule's card, which the owner may have changed.
    func decide(_ proposal: RetroProposal, apply: Bool, scope: RuleScope? = nil) async throws {
        try await change {
            do {
                let input = apply && proposal.isRule ? try JSONEncoder().encode(RetroDecisionPayload(triggers: scope)) : Data()
                let data = try await bridge(["retro-decide", String(proposal.id), apply ? "apply" : "no"], input)
                drafts.proposals[proposal.id] = nil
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
