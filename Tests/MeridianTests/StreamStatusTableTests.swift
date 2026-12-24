import Foundation
import Testing
@testable import Meridian

/// Every combination of stream state, terminal state, error, subagent, pull request, review and kind, with the status it
/// gives. StreamStatusTable.txt was recorded before the rows used AgentState, so the statuses stay as they were.
/// Run with MERIDIAN_RECORD_STATUS_TABLE=1 to record it again.
private let words = ["Needs you", "Working", "Ready", "Review", "Offline", "Queued", "Answered", "Done", "Finished", "Sleeping"]

private func terminal(_ state: String, failed: Bool?, live: Bool, agent: String? = nil) -> WorkstreamTerminal {
    let agents = agent.map { [Subagent(id: "s/a", title: "Helper", role: "Explore", state: stateWord($0), revision: "", terminalID: "t")] } ?? []
    return WorkstreamTerminal(id: "t", title: "Claude", provider: "claude", state: stateWord(state), detail: "Detail.",
                              session: "s", terminalSocket: nil, live: live, nativeView: false, agents: agents, failed: failed)
}

private func cases() -> [(name: String, stream: Meridian.Stream, pulls: [String: PullRequest])] {
    var terminals: [(String, [WorkstreamTerminal])] = [("none", [])]
    for word in words {
        for failed in [nil, true] as [Bool?] {
            terminals.append(("\(word) failed=\(failed.map(String.init) ?? "-")", [terminal(word, failed: failed, live: true)]))
        }
        terminals.append(("\(word) offline", [terminal(word, failed: nil, live: false)]))
    }
    for (state, agent) in [("Working", "Needs you"), ("Review", "Needs you"), ("Review", "Working"), ("Ready", "Finished"), ("Working", "Sleeping")] {
        terminals.append(("\(state) agent=\(agent)", [terminal(state, failed: nil, live: true, agent: agent)]))
    }
    let url = URL(string: "https://github.com/example/project/pull/1")!
    let pulls: [(String, String?)] = [
        ("none", nil),
        ("review", #"{"state":"OPEN","checks":2,"finished":1,"failed":0,"viewerIsAuthor":true}"#),
        ("fixes", #"{"state":"OPEN","attention":["Changes requested"],"viewerIsAuthor":true}"#),
        ("conflict", #"{"state":"OPEN","attention":["Merge conflict"],"viewerIsAuthor":true}"#),
        ("merge", #"{"state":"OPEN","approved":true,"mergeable":"MERGEABLE","checks":2,"finished":2,"failed":0}"#),
        ("merged", #"{"state":"MERGED"}"#),
    ]
    let reviews = ["none", "Changes requested", "Reviewing", "Passed"]
    let tasks: [(String, [BeadsTask])] = [
        ("none", []),
        ("closed", [BeadsTask(id: "a", title: "Work", status: "closed", notes: nil, blockedReason: nil, unblockAction: nil)]),
        ("blocked", [BeadsTask(id: "b", title: "Work", status: "blocked", notes: nil, blockedReason: nil, unblockAction: nil,
                               waitingOn: "owner")]),
    ]
    var result: [(String, Meridian.Stream, [String: PullRequest])] = []
    for word in words {
        for (terminalsName, rowTerminals) in terminals {
            for (pullName, json) in pulls {
                for review in reviews {
                    for (taskName, rowTasks) in tasks {
                        for kind in [nil, "question"] as [String?] {
                            let history = review == "none" ? [] : [WorkstreamReview(
                                id: 1, revision: "", rules: "", status: reviewWord(review), request: "", evidence: "", diff: "", images: [],
                                localEvidence: nil, reviewers: [])]
                            let links = json == nil ? [] : [WorkstreamLink(kind: "pr", label: "PR", url: url)]
                            let stream = Meridian.Stream(
                                terminals: rowTerminals, agents: rowTerminals.flatMap(\.agents), tasks: rowTasks, links: links,
                                reviewHistory: history, pipeline: nil, documents: [], provider: "claude", session: nil,
                                terminalSocket: nil, sourceFolder: nil, worktreeBranch: nil, primary: nil, linearQuestions: nil,
                                live: true, nativeView: false, id: "s", title: "s", folder: "/tmp", reference: "",
                                state: stateWord(word), detail: "Detail.", created: "", kind: kind)
                            let rowPulls = try! json.map { [url.absoluteString: try JSONDecoder().decode(PullRequest.self, from: Data($0.utf8))] } ?? [:]
                            result.append(("\(word) | \(terminalsName) | pr \(pullName) | review \(review) | tasks \(taskName) | \(kind ?? "work")",
                                           stream, rowPulls))
                        }
                    }
                }
            }
        }
    }
    return result
}

private func table() -> [String] {
    cases().map { name, stream, pulls in
        let status = stream.status(pulls: pulls)
        return "\(name) => \(status.kind) \(status.label) | \(status.help) | idle=\(stream.isIdle(pulls: pulls))"
            + " complete=\(stream.readyToComplete(pulls: pulls))"
    }
}

/// The recorded file: a letter for each distinct result, then one letter per case, a run of equal letters as
/// "count letter", in lines of 120 characters.
private func encode(_ results: [String]) -> String {
    var letters: [String: Character] = [:]
    var legend: [String] = []
    for result in results where letters[result] == nil {
        let letter = Character(UnicodeScalar(UInt8(legend.count < 26 ? 97 + legend.count : 65 + legend.count - 26)))
        letters[result] = letter
        legend.append("\(letter) \(result)")
    }
    var body = ""
    var index = 0
    while index < results.count {
        var end = index
        while end < results.count && results[end] == results[index] { end += 1 }
        body += (end - index > 1 ? String(end - index) : "") + String(letters[results[index]]!)
        index = end
    }
    let lines = stride(from: 0, to: body.count, by: 120).map { start in
        String(body.dropFirst(start).prefix(120))
    }
    return (["\(results.count) cases"] + legend + ["--"] + lines).joined(separator: "\n") + "\n"
}

private func decode(_ text: String) -> [String] {
    let parts = text.components(separatedBy: "\n--\n")
    var legend: [Character: String] = [:]
    for line in parts[0].split(separator: "\n").dropFirst() {
        legend[line.first!] = String(line.dropFirst(2))
    }
    var results: [String] = []
    var count = ""
    for character in parts[1] where character != "\n" {
        if character.isNumber { count.append(character); continue }
        results += Array(repeating: legend[character]!, count: Int(count) ?? 1)
        count = ""
    }
    return results
}

@Test func streamStatusIsTheSameForEveryRecordedCase() throws {
    let file = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appending(path: "StreamStatusTable.txt")
    let rows = table()
    let results = rows.map { String($0[$0.range(of: " => ")!.upperBound...]) }
    if ProcessInfo.processInfo.environment["MERIDIAN_RECORD_STATUS_TABLE"] == "1" {
        try encode(results).write(to: file, atomically: true, encoding: .utf8)
    }
    let recorded = try String(contentsOf: file, encoding: .utf8)
    #expect(recorded.hasPrefix("\(rows.count) cases\n"))
    let expected = decode(recorded)
    #expect(expected.count == rows.count)
    // The first case whose status changed, by name.
    for (row, result) in zip(rows, expected) where !row.hasSuffix(" => " + result) {
        Issue.record("\(row)\n   was => \(result)")
        break
    }
}
