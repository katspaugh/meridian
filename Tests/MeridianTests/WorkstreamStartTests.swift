import Foundation
import Testing
@testable import Meridian

private let started = #"{"id":"mx-new","title":"New","folder":"/repo","provider":"codex","state":"Ready","detail":"","reference":"","created":"","live":true,"nativeView":false,"terminals":[{"id":"mx-new","title":"Codex","provider":"codex","state":"Ready","detail":"","live":true,"nativeView":false,"terminalSocket":"/tmp/test","agents":[]}],"agents":[],"tasks":[],"links":[]}"#

@Test @MainActor func startPublishesTerminalWithoutWaitingForListAndIgnoresEarlierPoll() async throws {
    var pending: CheckedContinuation<Data, Never>?
    var calls: [String] = []
    let store = Store { args, _ in
        calls.append(args[0])
        if args[0] == "list" && calls.count == 1 {
            return await withCheckedContinuation { pending = $0 }
        }
        #expect(args == ["start", "create", "", "/repo", "", "codex"])
        return Data(#"{"id":"mx-new","stream":\#(started)}"#.utf8)
    }
    let old = started.replacingOccurrences(of: "mx-new", with: "mx-old")
    store.rows = try JSONDecoder().decode([Meridian.Stream].self, from: Data("[\(old)]".utf8))
    let poll = Task { await store.refresh() }
    while pending == nil { await Task.yield() }
    let result = await store.start(["create", "", "/repo", "", "codex"])
    pending?.resume(returning: Data("[\(old)]".utf8))
    await poll.value
    #expect(result?.id == "mx-new" && result?.existing == false)
    #expect(store.rows.map(\.id) == ["mx-new", "mx-old"])
    #expect(store.rows.first?.terminals.first?.terminalSocket == "/tmp/test")
    #expect(!store.busy && store.error.isEmpty)
    #expect(calls == ["list", "start"])
}

@Test @MainActor func startRefreshesExistingMatches() async {
    var calls: [String] = []
    let store = Store { args, _ in
        calls.append(args[0])
        return Data((args[0] == "start" ? #"{"id":"mx-new","existing":true}"# : "[\(started)]").utf8)
    }
    let result = await store.start(["github-open", "https://github.com/o/r/issues/1", "", "codex"])
    #expect(result?.existing == true)
    #expect(store.rows.first?.id == result?.id)
    #expect(calls == ["start", "list"])
}
