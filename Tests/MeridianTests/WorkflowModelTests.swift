import Foundation
import Testing
@testable import Meridian

// Fixtures are the bridge's real output against a seeded and an empty data directory, with paths shortened.
private let seededSummary = #"""
{"period": "30d", "project": "all", "projects": [{"key": "/Users/example/Projects/acme-web", "label": "acme-web"}, {"key": "/Users/example/Projects/billing-service", "label": "billing-service"}], "headline": "50% pass first review", "intake": {"manual": 7, "scout": 3, "review_buddy": 2, "question": 2}, "implement": {"handoffs": 12, "by_provider": {"claude": {"episodes": 9, "first_pass": 3}, "codex": {"episodes": 3, "first_pass": 3}}, "by_model": {"claude-sonnet-5-5": {"episodes": 6, "first_pass": 1}, "claude-opus-5-5": {"episodes": 3, "first_pass": 2}, "gpt-5.2-codex": {"episodes": 3, "first_pass": 3}}}, "review": {"rounds": 20, "incomplete": 1, "episodes": 12, "first_pass": 6, "first_pass_rate": 0.5, "rounds_to_pass": 1.64, "disagreements": 2, "changes_requested": 8}, "merged": 5, "questions": {"asked": 2, "answered": 1, "built": 1}, "scout": {"resumed": 1, "delivered": 4}}
"""#

// The example document from the plan's Task 3, which predates the scout counts.
private let planSummary = #"""
{"period":"30d","project":"all","projects":[{"key":"…","label":"meridian"}],
 "headline":"62% pass first review",
 "intake":{"manual":14,"scout":9,"review_buddy":3,"question":6},
 "implement":{"handoffs":26,"by_provider":{"claude":{"episodes":15,"first_pass":10}},"by_model":{"claude-opus-5-5":{"episodes":9,"first_pass":7}}},
 "review":{"rounds":40,"incomplete":2,"episodes":26,"first_pass":16,"first_pass_rate":0.62,"rounds_to_pass":1.5,"disagreements":4,"changes_requested":10},
 "merged":19,
 "questions":{"asked":6,"answered":5,"built":2}}
"""#

private let emptySummary = #"""
{"period": "30d", "project": "all", "projects": [], "headline": "No reviews yet", "intake": {"manual": 0, "scout": 0, "review_buddy": 0, "question": 0}, "implement": {"handoffs": 0, "by_provider": {}, "by_model": {}}, "review": {"rounds": 0, "incomplete": 0, "episodes": 0, "first_pass": 0, "first_pass_rate": null, "rounds_to_pass": 0.0, "disagreements": 0, "changes_requested": 0}, "merged": 0, "questions": {"asked": 0, "answered": 0, "built": 0}, "scout": {"resumed": 0, "delivered": 0}}
"""#

private let retroWithProposals = #"""
{"enabled": false, "schedule": "weekly", "threshold": 5, "last_run": 1796637982.672704, "error": "", "counts": {"proposed": 3, "accepted": 0, "rejected": 1}, "pending": [{"id": 1, "kind": "project_rule", "project": "/Users/example/Projects/acme-web", "label": "acme-web", "text": "Cover each API error path with a test before handing off.", "rationale": "Reviewers requested changes for untested error paths in two workstreams.", "evidence": [{"stream": "mx-50z", "review": 2}, {"stream": "mx-fgi", "review": 7, "kind": "success"}], "base": "\n## Standing rule\n\nEvery migration ships with a test.\n", "status": "pending", "created": 1796807182.672704}, {"id": 2, "kind": "reviewer_instructions", "project": "", "label": "", "text": "Review the change.\n\nCheck that every new error path has a test.", "rationale": "Both reviewers missed untested error paths until the second round.", "evidence": [{"stream": "mx-50z", "review": 2}, {"stream": "mx-fgi", "review": 0}], "base": "Review the change.", "status": "pending", "created": 1796807282.672704}]}
"""#

private let emptyRetro = #"""
{"enabled": true, "schedule": "weekly", "threshold": 5, "last_run": null, "error": "Install Claude Code or Codex and sign in to enable bot assessments.", "counts": {"proposed": 0, "accepted": 0, "rejected": 0}, "pending": []}
"""#

private let rulesList = #"""
[{"project": "/Users/example/Projects/acme-web", "label": "acme-web", "rules": ["Every migration ships with a test that runs it on a copy of production data.", "Keep public API changes behind a feature flag until the client ships."], "chars": 185, "over_limit": false}, {"project": "/Users/example/Projects/billing-service", "label": "billing-service", "rules": [], "chars": 0, "over_limit": false}]
"""#

private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
    try WorkflowStore.decode(type, Data(json.utf8))
}

private func object(_ value: some Encodable) throws -> NSDictionary {
    try JSONSerialization.jsonObject(with: JSONEncoder().encode(value)) as! NSDictionary
}

@Test func workflowSummaryDecodesTheBridgeDocument() throws {
    let summary = try decode(WorkflowSummary.self, seededSummary)
    #expect(summary.headline == "50% pass first review")
    #expect(summary.projects.map(\.label) == ["acme-web", "billing-service"])
    #expect(summary.intake.reviewBuddy == 2)
    #expect(summary.implement.byModel["gpt-5.2-codex"]?.firstPass == 3)
    #expect(summary.implement.byProvider["claude"]?.rate == 3.0 / 9.0)
    #expect(summary.review.firstPassRate == 0.5 && summary.review.roundsToPass == 1.64)
    #expect(summary.review.changesRequested == 8)
    #expect(summary.scout == .init(resumed: 1, delivered: 4))

    let plan = try decode(WorkflowSummary.self, planSummary)
    #expect(plan.review.episodes == 26 && plan.merged == 19 && plan.questions.built == 2)
    #expect(plan.scout == nil)
}

@Test func emptyInstallSummaryDecodes() throws {
    let summary = try decode(WorkflowSummary.self, emptySummary)
    #expect(summary.headline == "No reviews yet")
    #expect(summary.review.firstPassRate == nil)
    #expect(summary.projects.isEmpty && summary.implement.byProvider.isEmpty)
    let retro = try decode(RetroState.self, emptyRetro)
    #expect(retro.lastRun == nil && retro.pending.isEmpty && retro.error.hasPrefix("Install Claude Code"))
    #expect(try decode([ProjectRules].self, "[]").isEmpty)
}

@Test func retroStateWithTwoPendingProposalsDecodes() throws {
    let retro = try decode(RetroState.self, retroWithProposals)
    #expect(retro.pending.count == 2)
    #expect(retro.pending[0].isRule && retro.pending[0].label == "acme-web")
    #expect(retro.pending[1].kind == "reviewer_instructions" && !retro.pending[1].isRule)
    #expect(retro.pending[0].evidence.map(\.kind) == [nil, "success"])
    #expect(retro.pending[1].evidence == [RetroEvidence(stream: "mx-50z", review: 2), RetroEvidence(stream: "mx-fgi", review: 0)])
    #expect(retro.counts == .init(proposed: 3, accepted: 0, rejected: 1))
}

@Test func rulesListDecodes() throws {
    let rules = try decode([ProjectRules].self, rulesList)
    #expect(rules.map(\.rules.count) == [2, 0])
    #expect(rules[0].chars == 185 && !rules[0].overLimit)
}

@Test func reviewerSettingsPayloadEncodesOnlyWhatChanged() throws {
    #expect(try object(ReviewerSettingsPayload(enabled: ["codex"])) == ["enabled": ["codex"]])
    #expect(try object(ReviewerSettingsPayload(instructions: "New", previousInstructions: "Old"))
            == ["instructions": "New", "previousInstructions": "Old"])
}

@Test func reviewRequestsPayloadAlwaysSendsTheScope() throws {
    let open = ReviewRequestSettings(githubRepositories: nil, reviewRequests: ["a/b": "/checkouts/b"])
    #expect(try object(open) == ["github_repositories": NSNull(), "review_requests": ["a/b": "/checkouts/b"]])
    let scoped = ReviewRequestSettings(githubRepositories: ["a/b"], reviewRequests: [:])
    #expect(try object(scoped) == ["github_repositories": ["a/b"], "review_requests": [:]])
    let decoded = try decode(ReviewRequestSettings.self, #"{"github_repositories": null, "review_requests": {}}"#)
    #expect(decoded == ReviewRequestSettings(githubRepositories: nil, reviewRequests: [:]))
}

@Test func retroSettingsPayloadUsesBridgeValues() throws {
    #expect(try object(RetroSettingsPayload(schedule: "daily")) == ["schedule": "daily"])
    #expect(try object(RetroSettingsPayload(threshold: 7)) == ["threshold": 7])
}

@Test func rulesSavePayloadCarriesThePreviousRules() throws {
    let payload = RulesSavePayload(rules: ["Keep A"], previousRules: ["Keep A", "Drop B"])
    #expect(try object(payload) == ["rules": ["Keep A"], "previousRules": ["Keep A", "Drop B"]])
}

@Test func scopedRulesDecodeBesidePlainOnesAndEncodeBack() throws {
    let json = #"""
    [{"project": "/p", "label": "p", "chars": 9, "over_limit": false, "rules":
      ["Plain", {"text": "Scoped", "paths": ["Sources/*.swift"], "commands": ["git push"], "phase": "tool"}]}]
    """#
    let rules = try #require(try decode([ProjectRules].self, json).first).rules
    let scope = RuleScope(paths: ["Sources/*.swift"], commands: ["git push"], phase: .tool)
    #expect(rules == ["Plain", StandingRule(text: "Scoped", scope: scope)])
    // A rule that always applies is still sent as plain text.
    #expect(try object(RulesSavePayload(rules: rules, previousRules: ["Plain"])) == [
        "rules": ["Plain", ["text": "Scoped", "paths": ["Sources/*.swift"], "commands": ["git push"], "phase": "tool"]],
        "previousRules": ["Plain"]])
}

@Test func retroProposalScopeDecodesWhenPresent() throws {
    let proposals = try decode(RetroState.self, retroWithProposals.replacingOccurrences(
        of: #""kind": "project_rule","#,
        with: #""kind": "project_rule", "triggers": {"paths": [], "commands": ["git push"], "phase": "tool"},"#)).pending
    #expect(proposals.map(\.triggers) == [RuleScope(paths: [], commands: ["git push"], phase: .tool), nil])
    #expect(try object(RetroDecisionPayload(triggers: nil)) == ["triggers": NSNull()])
    #expect(try object(RetroDecisionPayload(triggers: RuleScope(phase: .handoff)))
            == ["triggers": ["paths": [], "commands": [], "phase": "handoff"]])
}

@Test func scopeDraftKeepsOnlyWhatItsPhaseUses() {
    #expect(ScopeDraft(nil) == ScopeDraft() && ScopeDraft().scope == nil)
    var draft = ScopeDraft(RuleScope(paths: ["a", "b"], commands: ["c, d"], phase: .tool))
    #expect(draft.paths == "a\nb" && draft.commands == "c, d")
    draft.paths = " Sources/*.swift \n\n"
    #expect(draft.scope == RuleScope(paths: ["Sources/*.swift"], commands: ["c, d"], phase: .tool))
    draft.phase = .handoff
    #expect(draft.scope == RuleScope(phase: .handoff))
    draft.phase = .always
    #expect(draft.scope == nil)
    draft.phase = .tool  // Switching back finds the typed patterns again.
    #expect(draft.scope?.paths == ["Sources/*.swift"])
}

@Test func scopeSummariesNameTheTriggers() {
    #expect(RuleScope(paths: ["a", "b"], commands: ["c"], phase: .tool).summary == "When touching a, b or running c")
    #expect(RuleScope(commands: ["c"], phase: .tool).summary == "When running c")
    #expect(RuleScope(phase: .tool).summary == "With the first tool call")
    #expect(RuleScope(phase: .handoff).summary == "At handoff")
}

@Test func lineDiffMarksAddedAndRemovedLines() {
    let diff = LineDiff(from: "Review.\nCite lines.\nBe brief.", to: "Review.\nCite file and line.\nBe brief.\nTest errors.")
    #expect(diff.lines.map(\.kind) == [.same, .removed, .added, .same, .added])
    #expect(diff.lines.map(\.text) == ["Review.", "Cite lines.", "Cite file and line.", "Be brief.", "Test errors."])
}

@Test func researcherSettingsRoundTrip() throws {
    let settings = try decode(ResearcherSettings.self, #"{"question_provider": "codex", "researcher_prompt": "Answer it."}"#)
    #expect(settings == ResearcherSettings(questionProvider: "codex", researcherPrompt: "Answer it."))
    #expect(try object(ResearcherSettingsPayload(questionProvider: "claude")) == ["question_provider": "claude"])
    #expect(try object(ResearcherSettingsPayload(researcherPrompt: "")) == ["researcher_prompt": ""])
}

@Test func managerCardPagesShowRetroOnlyWhenItHasProposals() {
    // An empty workstream card is Manager's "Nothing from Meridian", never a Retro page.
    #expect(ManagerSlot.page(0, asks: 0, messages: 0, retro: false) == .nothing)
    #expect(ManagerSlot.page(0, asks: 1, messages: 1, retro: false) == .ask(0))
    #expect(ManagerSlot.page(1, asks: 1, messages: 1, retro: false) == .message(0))
    #expect(ManagerSlot.page(2, asks: 1, messages: 1, retro: true) == .retro)
    #expect(ManagerSlot.page(0, asks: 0, messages: 0, retro: true) == .retro)
}
