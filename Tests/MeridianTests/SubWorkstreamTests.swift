import Foundation
import Testing
@testable import Meridian

private func row(_ id: String, parent: String? = nil, state: String = "Working", created: String = "",
                 subAttention: Bool = false) -> Meridian.Stream {
    Meridian.Stream(terminals: [], agents: [], tasks: [], links: [], pipeline: nil,
                    documents: [], provider: "claude", session: nil, terminalSocket: nil,
                    sourceFolder: nil, worktreeBranch: nil, primary: nil, linearQuestions: nil,
                    live: false, nativeView: false, id: id, title: id, folder: "/tmp",
                    reference: "", state: state, detail: "", created: created,
                    parentStream: parent, subAttention: subAttention)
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

@Test func parentNeedsAttentionWhenChildDoes() {
    #expect(row("epic", subAttention: true).needsAttention)
    #expect(!row("epic").needsAttention)
    #expect(!row("epic", state: "Done", subAttention: true).needsAttention)
}

@Test func bridgeRunsAsTheOwnerEvenWhenLaunchedFromAnAgentTerminal() {
    let base = ["MERIDIAN_TERMINAL": "term-1", "MERIDIAN_ISSUE": "mx-1", "PATH": "/usr/bin"]
    #expect(Bridge.environment(base, traced: false) == ["PATH": "/usr/bin"])
    #expect(Bridge.environment(base, traced: true) == ["PATH": "/usr/bin", "MERIDIAN_TRACE_REFRESH": "1"])
}
