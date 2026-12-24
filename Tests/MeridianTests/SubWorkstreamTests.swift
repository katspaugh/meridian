import Foundation
import Testing
@testable import Meridian

private func row(_ id: String, parent: String? = nil, state: String = "Working", created: String = "",
                 tasks: [BeadsTask] = []) -> Meridian.Stream {
    Meridian.Stream(terminals: [], agents: [], tasks: tasks, links: [], pipeline: nil,
                    documents: [], provider: "claude", session: nil, terminalSocket: nil,
                    sourceFolder: nil, worktreeBranch: nil, primary: nil, linearQuestions: nil,
                    live: false, nativeView: false, id: id, title: id, folder: "/tmp",
                    reference: "", state: stateWord(state), detail: "", created: created,
                    parentStream: parent)
}

@Test func topLevelExcludesChildren() {
    let rows = [row("epic"), row("part", parent: "epic")]
    #expect(rows.topLevel.map(\.id) == ["epic"])
}

@Test func childrenKeepCreationOrder() {
    let rows = [row("second", parent: "epic", created: "2026-12-07T10:00:02Z"), row("epic"),
                row("first", parent: "epic", created: "2026-12-07T10:00:01Z"), row("other", parent: "else")]
    #expect(rows.children(of: "epic").map(\.id) == ["first", "second"])
}

@Test func completedChildrenMoveFromSubmenuToCompleted() {
    let rows = [row("epic"), row("open", parent: "epic", created: "1"),
                row("merged", parent: "epic", state: "Done", created: "2")]
    #expect(rows.listedChildren(of: "epic").map(\.id) == ["open"])
    #expect(rows.sidebarRoots.map(\.id) == ["epic", "merged"])
    #expect(rows.sidebarRoots.filter(Inbox.done.includes).map(\.id) == ["merged"])
    #expect(rows.sidebarRoots.filter(Inbox.active.includes).map(\.id) == ["epic"])
}

@Test func parentShowsAChildsRequestButNotItsWait() {
    func child(_ waitingOn: String) -> Meridian.Stream {
        row("part", parent: "epic", state: "Ready", tasks: [
            BeadsTask(id: "1", title: "Capture", status: "blocked", notes: nil, blockedReason: nil, unblockAction: nil,
                      waitingOn: waitingOn)])
    }
    let epic = row("epic", state: "Review"), done = row("epic", state: "Done"), busy = row("epic")
    #expect(epic.status(pulls: [:], in: [epic, child("owner")]).label == "Action needed")
    #expect(epic.status(pulls: [:], in: [epic, child("owner")]).streamID == "part")
    #expect(epic.status(pulls: [:], in: [epic, child("other")]).label == "Idle")
    #expect(done.status(pulls: [:], in: [done, child("owner")]).label == "Completed")
    #expect(busy.status(pulls: [:], in: [busy, child("owner")]).label == "Working")
}

@Test func bridgeRunsAsTheOwnerEvenWhenLaunchedFromAnAgentTerminal() {
    let base = ["MERIDIAN_TERMINAL": "term-1", "MERIDIAN_ISSUE": "mx-1", "PATH": "/usr/bin"]
    #expect(Bridge.environment(base, traced: false) == ["PATH": "/usr/bin"])
    #expect(Bridge.environment(base, traced: true) == ["PATH": "/usr/bin", "MERIDIAN_TRACE_REFRESH": "1"])
}
