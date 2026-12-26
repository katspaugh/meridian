import Foundation
import Testing
@testable import Meridian

private func pull(_ json: String) throws -> PullRequest {
    try JSONDecoder().decode(PullRequest.self, from: Data(json.utf8))
}

private func task(_ status: String, action: String? = nil, waitingOn: String? = nil) -> BeadsTask {
    BeadsTask(id: status, title: "Work", status: status, notes: nil, blockedReason: nil, unblockAction: action,
              waitingOn: waitingOn)
}

private func terminal(_ state: String, failed: Bool? = nil, live: Bool = true) -> WorkstreamTerminal {
    WorkstreamTerminal(id: state, title: "Claude", provider: "claude", state: stateWord(state), detail: "",
                       session: nil, terminalSocket: nil, live: live, nativeView: false, agents: [], failed: failed)
}

@Test func anAgentWhoseQuestionEndedItsTurnTakesMessages() throws {
    func accepts(_ state: String, _ more: String = "") throws -> Bool {
        let json = #"{"id":"t","title":"Claude","provider":"claude","detail":"","live":true,"nativeView":false,"agents":[],"state":"\#(state)"\#(more)}"#
        return try JSONDecoder().decode(WorkstreamTerminal.self, from: Data(json.utf8)).acceptsMessage
    }
    #expect(try accepts("Ready") && accepts("Review") && accepts("Needs you", #","takesPrompt":true"#))
    // Without the bridge's word for it a dialog may be open, and Enter would pick an answer.
    #expect(try !accepts("Needs you") && !accepts("Working") && !accepts("Working", #","takesPrompt":true"#))
}

private func stream(_ state: String, terminals: [WorkstreamTerminal] = [], tasks: [BeadsTask] = [],
                    pulls: Int = 0, kind: String? = nil, reviews: [WorkstreamReview] = []) -> Meridian.Stream {
    let links = (0..<pulls).map { WorkstreamLink(kind: "pr", label: "PR", url: url($0)) }
    return Meridian.Stream(terminals: terminals, agents: [], tasks: tasks, links: links, reviewHistory: reviews, pipeline: nil, documents: [],
                           provider: "claude", session: nil, terminalSocket: nil, sourceFolder: nil, worktreeBranch: nil,
                           primary: nil, linearQuestions: nil, live: true, nativeView: false, id: "s", title: "s",
                           folder: "/tmp", reference: "", state: stateWord(state), detail: "", created: "", kind: kind)
}

private func url(_ number: Int) -> URL { URL(string: "https://github.com/example/project/pull/\(number)")! }

private let inReview = #"{"state":"OPEN","checks":2,"finished":1,"failed":0,"viewerIsAuthor":true,"waitingForReview":true}"#

@Test func aQuestionAndAnErrorAreDifferent() {
    #expect(stream("Needs you", terminals: [terminal("Needs you")]).status(pulls: [:]).kind == .input)
    #expect(stream("Needs you", terminals: [terminal("Needs you", failed: true)]).status(pulls: [:]).kind == .error)
    let both = stream("Needs you", terminals: [terminal("Needs you", failed: true), terminal("Needs you")])
    #expect(both.status(pulls: [:]).kind == .input)
}

@Test func reviewerFindingsDoNotAskForInput() {
    // The bridge reports "Needs you" for the stream while its agent sits idle.
    #expect(stream("Needs you", terminals: [terminal("Review")]).status(pulls: [:]).label == "Idle")
}

@Test func findingsWaitingForDeliveryAreNotWork() {
    func review(_ status: String) -> WorkstreamReview {
        WorkstreamReview(id: 1, revision: "", rules: "", status: reviewWord(status), request: "", evidence: "", diff: "",
                         images: [], localEvidence: nil, reviewers: [])
    }
    #expect(stream("Working", terminals: [terminal("Review")], reviews: [review("Changes requested")]).status(pulls: [:]).label == "Idle")
    #expect(stream("Working", terminals: [terminal("Working")], reviews: [review("Changes requested")]).status(pulls: [:]).label == "Working")
    #expect(stream("Working", terminals: [terminal("Review")], reviews: [review("Reviewing")]).status(pulls: [:]).label == "Working")
}

@Test(arguments: [
    (inReview, "PR in review"),
    (#"{"state":"DRAFT"}"#, "Draft PR"),
    (#"{"state":"DRAFT","failed":1}"#, "PR needs fixes"),
    (#"{"state":"OPEN","attention":["Changes requested"]}"#, "PR needs fixes"),
    (#"{"state":"OPEN","attention":["Merge conflict"],"viewerIsAuthor":false}"#, "PR in review"),
    (#"{"state":"OPEN","approved":true,"mergeable":"MERGEABLE","checks":2,"finished":2,"failed":0}"#, "Ready to merge"),
    (#"{"state":"OPEN","approved":true,"mergeable":"MERGEABLE","checks":2,"finished":1,"failed":0}"#, "Waiting"),
    (#"{"state":"OPEN","approved":true,"mergeable":"UNKNOWN","checks":2,"finished":2,"failed":0}"#, "Waiting"),
    (#"{"state":"OPEN","approved":true,"mergeable":"MERGEABLE"}"#, "Waiting"),
    (#"{"state":"MERGED"}"#, "Idle"),
])
func pullRequestDecidesTheStatusOfIdleWork(json: String, label: String) throws {
    #expect(try stream("Review", pulls: 1).status(pulls: [url(0).absoluteString: pull(json)]).label == label)
}

@Test func anUnreadablePullGivesNoStatus() {
    #expect(stream("Review", pulls: 1).status(pulls: [:]).label == "Idle")
}

@Test func theMostPressingPullWinsAndIsTheTarget() throws {
    let pulls = try [url(0).absoluteString: pull(inReview),
                     url(1).absoluteString: pull(#"{"state":"OPEN","failed":2}"#)]
    let status = stream("Review", pulls: 2).status(pulls: pulls)
    #expect(status.kind == .fixes)
    guard case let .pull(target) = status.target else { Issue.record("no pull target"); return }
    #expect(target == url(1))
}

@Test func blockedTaskShowsActionOnlyWhenItIsTheOwners() throws {
    let pulls = try [url(0).absoluteString: pull(inReview)]
    func label(_ blocked: BeadsTask, pulls count: Int = 0) -> String {
        stream("Ready", tasks: [blocked], pulls: count).status(pulls: pulls).label
    }
    #expect(label(task("blocked", waitingOn: "owner"), pulls: 1) == "Action needed")
    #expect(label(task("blocked", action: "Approve run 1", waitingOn: "other"), pulls: 1) == "PR in review")
    #expect(label(task("blocked", action: "Approve run 1"), pulls: 1) == "Action needed")
    // An older task whose text does not say who must act never asks for the owner.
    for action in ["Wait for Sam to approve PR 1, then merge it", "Nothing to do now", "Merge PR 1", "Mahdi replies", "Run 123 is awaiting approval",
                   "Open PR 12 is waiting for Sam", "In this workstream, wait for review", nil] {
        #expect(label(task("blocked", action: action), pulls: 1) == "PR in review")
        #expect(label(task("blocked", action: action)) == "Waiting")
    }
}

@Test func workingHidesTheOwnersTaskAndTheRestFallsBack() {
    let owners = task("blocked", waitingOn: "owner")
    #expect(stream("Working", tasks: [owners]).status(pulls: [:]).label == "Working")
    #expect(stream("Review", tasks: [task("closed")]).status(pulls: [:]).label == "Ready to complete")
    #expect(stream("Offline").status(pulls: [:]).label == "Offline")
    #expect(stream("Offline", tasks: [owners]).status(pulls: [:]).label == "Action needed")
    #expect(stream("Review", kind: "question").status(pulls: [:]).label == "Answered")
}

@Test func onlyAnEmptyPromptFoldsAway() {
    #expect(stream("Ready").isIdle(pulls: [:]))
    #expect(!stream("Review").isIdle(pulls: [:]))
    #expect(!stream("Ready", tasks: [task("blocked")]).isIdle(pulls: [:]))
}

/// Prints the status of the real workstreams in `scripts/probes/stream_statuses.sh`'s snapshot.
@Test(.enabled(if: ProcessInfo.processInfo.environment["MERIDIAN_STATUS_SNAPSHOT"] != nil))
func liveStreamStatuses() throws {
    let folder = URL(fileURLWithPath: try #require(ProcessInfo.processInfo.environment["MERIDIAN_STATUS_SNAPSHOT"]))
    let rows = try JSONDecoder().decode([Meridian.Stream].self, from: Data(contentsOf: folder.appending(path: "rows.json")))
    let pulls = try JSONDecoder().decode([String: PullRequest].self, from: Data(contentsOf: folder.appending(path: "pulls.json")))
    for row in rows where row.state != .done {
        let status = row.status(pulls: pulls, in: rows)
        print("STATUS", status.label.padding(toLength: 18, withPad: " ", startingAt: 0), row.id.padding(toLength: 8, withPad: " ", startingAt: 0),
              "raw=" + row.state.word, status.needsOwner ? "[orange]" : "", "|", status.help.prefix(150))
    }
}
