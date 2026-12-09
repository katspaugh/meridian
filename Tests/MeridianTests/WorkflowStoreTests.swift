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
