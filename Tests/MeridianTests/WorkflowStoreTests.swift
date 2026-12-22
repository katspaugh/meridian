import Foundation
import Testing
@testable import Meridian

private struct BridgeFailure: LocalizedError {
    var errorDescription: String? { "The bridge failed." }
}

/// Stands in for the bridge: the server-side reviewer settings, and gates that hold one read or one save open.
private actor FakeBridge {
    private(set) var reviewerEnabled = ["claude", "codex"]
    private(set) var calls: [String] = []
    var failing: Set<String> = []
    private var holdRead = false, holdSave = false
    private var heldRead: CheckedContinuation<Void, Never>?
    private var heldSave: CheckedContinuation<Void, Never>?

    var readHeld: Bool { heldRead != nil }
    var saveHeld: Bool { heldSave != nil }
    func count(_ action: String) -> Int { calls.filter { $0 == action }.count }
    func fail(_ action: String) { failing.insert(action) }
    func holdNextReviewerRead() { holdRead = true }
    func holdNextSave() { holdSave = true }
    func releaseRead() { heldRead?.resume(); heldRead = nil }
    func releaseSave() { heldSave?.resume(); heldSave = nil }

    func run(_ args: [String], _ input: Data) async throws -> Data {
        let action = args[0]
        calls.append(action)
        if failing.contains(action) { throw BridgeFailure() }
        switch action {
        case "reviewer-settings" where input.isEmpty:
            let snapshot = reviewerEnabled  // What the bridge read before any later save.
            if holdRead { holdRead = false; await withCheckedContinuation { heldRead = $0 } }
            return reviewer(snapshot)
        case "reviewer-settings":
            if holdSave { holdSave = false; await withCheckedContinuation { heldSave = $0 } }
            let payload = try JSONSerialization.jsonObject(with: input) as! [String: Any]
            reviewerEnabled = payload["enabled"] as! [String]
            return reviewer(reviewerEnabled)
        case "workflow-summary":
            return Data(#"{"period": "30d", "project": "all", "projects": [], "headline": "No reviews yet", "intake": {"manual": 0, "scout": 0, "review_buddy": 0, "question": 0}, "implement": {"handoffs": 0, "by_provider": {}, "by_model": {}}, "review": {"rounds": 0, "incomplete": 0, "episodes": 0, "first_pass": 0, "first_pass_rate": null, "rounds_to_pass": 0.0, "disagreements": 0, "changes_requested": 0}, "merged": 0, "questions": {"asked": 0, "answered": 0, "built": 0}, "scout": {"resumed": 0, "delivered": 0}}"#.utf8)
        case "retro-state":
            return Data(#"{"enabled": true, "schedule": "weekly", "threshold": 5, "last_run": null, "error": "", "counts": {"proposed": 0, "accepted": 0, "rejected": 0}, "pending": []}"#.utf8)
        case "rules-list":
            return Data("[]".utf8)
        case "review-requests":
            return Data(#"{"github_repositories": null, "review_requests": {}}"#.utf8)
        case "researcher-settings":
            return Data(#"{"question_provider": "claude", "researcher_prompt": "Answer the question."}"#.utf8)
        default:
            Issue.record("Unexpected bridge action \(args)")
            throw BridgeFailure()
        }
    }

    private func reviewer(_ enabled: [String]) -> Data {
        try! JSONSerialization.data(withJSONObject: ["enabled": enabled, "instructions": "Review the change."])
    }
}

@MainActor private func until(_ condition: () async -> Bool) async throws {
    for _ in 0..<1000 {
        if await condition() { return }
        try await Task.sleep(for: .milliseconds(5))
    }
    Issue.record("Timed out waiting for the bridge")
}

@MainActor @Test func readThatOverlappedASaveIsDroppedAndReadAgain() async throws {
    let fake = FakeBridge()
    let store = WorkflowStore(bridge: { try await fake.run($0, $1) })
    await fake.holdNextReviewerRead()
    let loading = Task { await store.load() }
    try await until { await fake.readHeld }  // The load read both reviewers on before the toggle.

    try await store.saveReviewer(ReviewerSettingsPayload(enabled: ["claude"]))
    #expect(store.reviewer?.enabled == ["claude"])

    await fake.releaseRead()
    await loading.value
    // The stale "both on" read is never shown; the store read again after the save.
    #expect(store.reviewer?.enabled == ["claude"])
    #expect(await fake.count("reviewer-settings") == 3)  // Stale read, save, fresh read.
}

@MainActor @Test func readThatFinishesDuringASaveWaitsForItThenReloads() async throws {
    let fake = FakeBridge()
    let store = WorkflowStore(bridge: { try await fake.run($0, $1) })
    await fake.holdNextReviewerRead()
    let loading = Task { await store.load() }
    try await until { await fake.readHeld }

    await fake.holdNextSave()
    let saving = Task { try await store.saveReviewer(ReviewerSettingsPayload(enabled: ["codex"])) }
    try await until { await fake.saveHeld }
    await fake.releaseRead()
    await loading.value
    #expect(store.reviewer == nil)  // Dropped: it may predate the save still running.

    await fake.releaseSave()
    try await saving.value
    try await until { await fake.count("reviewer-settings") == 3 && store.summary != nil }
    #expect(store.reviewer?.enabled == ["codex"])
}

@MainActor @Test func failedLoadWaitsForTheRegularIntervalBeforeRetrying() async throws {
    let fake = FakeBridge()
    await fake.fail("rules-list")
    let store = WorkflowStore(bridge: { try await fake.run($0, $1) })
    store.visible = true
    await store.tick()
    #expect(store.loadError == "The bridge failed.")
    await store.tick()
    await store.tick()
    #expect(await fake.count("rules-list") == 1)
}

@MainActor @Test func workflowLinkHandsItsNodeToOneWindow() {
    WorkflowLink.open(.review)
    #expect(WorkflowLink.take() == .review)
    #expect(WorkflowLink.take() == nil)
}

@Test func ruleDeleteCannotReplaceAnOpenEditsBase() {
    var edit = RulesEdit()
    edit.beginEdit(0, rules: ["Old first", "Second"])
    // Rules reload underneath with a new rule at index 0; a trash click on another row must not start a delete.
    edit.beginDelete(2, rules: ["Someone else's rule", "Old first", "Second"])
    #expect(edit.deleting == nil)
    let saved = edit.edited("New first")
    #expect(saved?.rules == ["New first", "Second"])
    #expect(saved?.previous == ["Old first", "Second"])  // The bridge refuses this against the newer rules.
    edit.endEdit()
    #expect(edit.idle)
}

@Test func ruleEditSavesItsScope() {
    let scope = RuleScope(paths: ["*.py"], phase: .tool)
    var edit = RulesEdit()
    edit.beginEdit(0, rules: [StandingRule(text: "A", scope: scope), "B"])
    let widened = edit.edited("A")
    #expect(widened?.rules == ["A", "B"])
    #expect(widened?.previous == [StandingRule(text: "A", scope: scope), "B"])
    #expect(edit.edited("A", scope: scope)?.rules == edit.edited("A")?.previous)
}

@MainActor @Test func decisionsSendAScopeOnlyForAnAppliedRule() async throws {
    let json = #"""
    [{"id": 1, "kind": "project_rule", "project": "/a", "label": "a", "text": "t", "rationale": "", "evidence": [], "base": "", "status": "pending", "created": 0},
     {"id": 2, "kind": "reviewer_instructions", "project": "", "label": "", "text": "t", "rationale": "", "evidence": [], "base": "", "status": "pending", "created": 0}]
    """#
    let proposals = try WorkflowStore.decode([RetroProposal].self, Data(json.utf8))
    var inputs: [String: String] = [:]
    let store = WorkflowStore(bridge: { args, input in
        if args[0] == "retro-decide" { inputs[args[1...].joined(separator: " ")] = String(decoding: input, as: UTF8.self) }
        throw CancellationError()
    })
    try? await store.decide(proposals[0], apply: true, scope: RuleScope(phase: .handoff))
    try? await store.decide(proposals[0], apply: false, scope: RuleScope(phase: .handoff))
    try? await store.decide(proposals[1], apply: true, scope: nil)
    #expect(inputs["1 apply"]?.contains(#""phase":"handoff""#) == true)
    #expect(inputs["1 no"] == "" && inputs["2 apply"] == "")
}

@Test func ruleDeleteKeepsTheRulesItBeganFrom() {
    var edit = RulesEdit()
    edit.beginDelete(1, rules: ["A", "B", "C"])
    edit.beginEdit(0, rules: ["A", "B", "C"])
    #expect(edit.editing == nil)
    let deleted = edit.deleted()
    #expect(deleted?.rules == ["A", "C"])
    #expect(deleted?.previous == ["A", "B", "C"])
    edit.endDelete()
    edit.beginDelete(5, rules: ["A"])
    #expect(edit.idle)
}

@Test func reviewerDraftKeepsTheInstructionsItStartedFrom() {
    var draft = InstructionsDraft()
    #expect(draft.shown("Review the change.") == "Review the change.")
    #expect(draft.change("Review the change.") == nil)
    draft.type("Review the change.\nCheck tests.", current: "Review the change.")
    // The instructions reload underneath with Retro's edit; the save still names the text the edit began from.
    let change = draft.change("Review the change carefully.")
    #expect(change?.text == "Review the change.\nCheck tests.")
    #expect(change?.previous == "Review the change.")
    draft.type("Review the change.", current: "Review the change carefully.")
    // Typed back to where it began: the draft is gone and the panel shows the current instructions.
    #expect(draft.change("Review the change carefully.") == nil)
    #expect(draft.shown("Review the change carefully.") == "Review the change carefully.")
}

@MainActor @Test func panelDraftsOutliveThePanel() {
    // Panels read and write their edits here; the store outlives every panel, so closing one keeps them.
    let store = WorkflowStore(bridge: { _, _ in Data() })
    store.drafts.reviewer.type("Typed", current: "Saved")
    store.drafts.rules["/p", default: RuleDraft()].edit.beginEdit(0, rules: ["Rule"])
    store.drafts.rules["/p", default: RuleDraft()].text = "Rule, edited"
    #expect(store.drafts.reviewer.shown("Saved") == "Typed")
    #expect(store.drafts.rules["/p"]?.edit.edited("Rule, edited")?.rules == ["Rule, edited"])
}

@Test func savedRequestRowsKeepTheirIdentityAcrossRenders() {
    let settings = ReviewRequestSettings(githubRepositories: ["o/a"], reviewRequests: ["o/b": "/b", "o/a": "/a"])
    let first = ReviewRequestsDraft(settings), second = ReviewRequestsDraft(settings)
    #expect(first == second)
    #expect(first.rows.map(\.repo) == ["o/a", "o/b"])
    #expect(first.limit && first.scope == "o/a")
}

@Test(arguments: [
    (false, false, true as Bool?, false, true),   // The switch is on in ManagerStore before retro-state catches up.
    (false, false, false as Bool?, true, false),  // Turned off: retro-state still says on.
    (true, false, true as Bool?, true, false),    // Already running.
    (false, true, true as Bool?, true, false),    // The switch is saving.
    (false, false, nil as Bool?, true, true),     // Bots not loaded yet: retro-state decides.
])
func retroRunNowFollowsTheBotSwitch(running: Bool, pending: Bool, bot: Bool?, retro: Bool, expected: Bool) {
    #expect(retroRunNowEnabled(running: running, switchPending: pending, botEnabled: bot, retroEnabled: retro) == expected)
}

@Test func proposalsOutsideTheProjectFilterAreHidden() throws {
    let json = #"""
    [{"id": 1, "kind": "project_rule", "project": "/a", "label": "a", "text": "t", "rationale": "", "evidence": [], "base": "", "status": "pending", "created": 0},
     {"id": 2, "kind": "project_rule", "project": "/b", "label": "b", "text": "t", "rationale": "", "evidence": [], "base": "", "status": "pending", "created": 0},
     {"id": 3, "kind": "reviewer_instructions", "project": "", "label": "", "text": "t", "rationale": "", "evidence": [], "base": "", "status": "pending", "created": 0}]
    """#
    let proposals = try WorkflowStore.decode([RetroProposal].self, Data(json.utf8))
    #expect(proposals.filter { $0.shown(in: "all") }.map(\.id) == [1, 2, 3])
    #expect(proposals.filter { $0.shown(in: "/a") }.map(\.id) == [1, 3])
}

@Test func draftTypedBackToItsStartFollowsLaterChanges() {
    var draft = InstructionsDraft()
    draft.type("Review the change.x", current: "Review the change.")
    draft.type("Review the change.", current: "Review the change.")  // The typed character deleted again.
    // Retro's proposal is applied: the panel shows the new instructions, not the old text.
    #expect(draft.shown("Review the change carefully.") == "Review the change carefully.")
    #expect(draft.change("Review the change carefully.") == nil)
    #expect(draft == InstructionsDraft())
}

@Test func keptRuleEditEndsWhenItsRowIsGone() {
    var edit = RulesEdit()
    edit.beginEdit(2, rules: ["A", "B", "C"])
    edit.fit(3)
    #expect(edit.editing == 2)
    edit.fit(2)  // Someone shortened the rules file by hand.
    #expect(edit.idle)
    edit.beginDelete(1, rules: ["A", "B"])
    edit.fit(1)
    #expect(edit.idle)
}
