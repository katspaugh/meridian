import Foundation
import Testing
@testable import Meridian

private let first = URL(string: "https://github.com/example/project/pull/1")!
private let second = URL(string: "https://github.com/example/project/pull/2")!

private func stream(state: String, linkedPR: Bool, pipelinePR: Bool) -> Meridian.Stream {
    var links = [WorkstreamLink(kind: "linear", label: "Issue", url: URL(string: "https://linear.app/issue/EX-1")!)]
    if linkedPR { links.append(WorkstreamLink(kind: "pr", label: "PR", url: first)) }
    let phase = PipelinePhase(id: "pr", label: "PR", mark: "done", detail: "", time: nil,
                              estimate: false, url: second, tasks: nil)
    let pipeline = pipelinePR ? Pipeline(name: "Work", startedAt: 0, finishAt: nil, finished: nil,
                                         needsYou: false, polling: true, frozen: false, activeAgents: 0, phases: [phase]) : nil
    let task = BeadsTask(id: "1", title: "Work", status: "closed", notes: nil, blockedReason: nil, unblockAction: nil)
    return Meridian.Stream(terminals: [], agents: [], tasks: [task], links: links, pipeline: pipeline,
                           documents: [], provider: "codex", session: nil, terminalSocket: nil,
                           sourceFolder: nil, worktreeBranch: nil, primary: nil, linearQuestions: nil,
                           live: false, nativeView: false, id: "stream", title: "Work", folder: "/tmp",
                           reference: "", state: state, detail: "", created: "")
}

@Test(arguments: ["Idle", "Review", "Working"])
func completionRequiresFinishedWorkAndResolvedPRs(workState: String) throws {
    func check(_ states: [URL: String], linkedPR: Bool = true, pipelinePR: Bool = false,
               ready: Bool, sourceLocation: SourceLocation = #_sourceLocation) throws {
        var pulls: [String: PullRequest] = [:]
        for (url, state) in states {
            let data = try JSONEncoder().encode(["state": state])
            pulls[url.absoluteString] = try JSONDecoder().decode(PullRequest.self, from: data)
        }
        let work = stream(state: workState, linkedPR: linkedPR, pipelinePR: pipelinePR)
        let expected = ready && workState != "Working"
        let cue = work.nextCue(pulls: pulls)
        let hasCue = if case .complete = cue { true } else { false }
        #expect(hasCue == expected, sourceLocation: sourceLocation)
        #expect(work.canCompleteFromDashboard(pulls: pulls) == expected, sourceLocation: sourceLocation)
    }

    try check([:], linkedPR: false, ready: true)
    try check([:], ready: false)
    for state in ["OPEN", "DRAFT", "UNKNOWN"] {
        try check([first: state], ready: false)
    }
    for state in ["CLOSED", "MERGED"] {
        try check([first: state], ready: true)
    }
    try check([:], linkedPR: false, pipelinePR: true, ready: false)
    try check([first: "MERGED", second: "OPEN"], pipelinePR: true, ready: false)
    try check([first: "MERGED", second: "CLOSED"], pipelinePR: true, ready: true)
}
