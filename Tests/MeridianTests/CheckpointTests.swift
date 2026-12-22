import Foundation
import Testing
@testable import Meridian

@Test func checkpointsLoadNewestFirstFromTheBridge() async throws {
    let rows = try await Checkpoint.load("mx-1") { args in
        #expect(args == ["checkpoint-list", "mx-1"])
        return Data(#"[{"seq":2,"time":20.5,"kind":"safety","summary":"Before rewinding to checkpoint 1"},{"seq":1,"time":10,"kind":"turn","summary":"Added the parser."}]"#.utf8)
    }
    #expect(rows.map(\.seq) == [2, 1])
    #expect(rows[1].summary == "Added the parser.")
    #expect(rows[0].date == Date(timeIntervalSince1970: 20.5))
}

@Test func forkOffersEveryAgentButNoShell() {
    #expect(Checkpoint.agents.map(\.provider) == ["claude", "codex", "opencode", "agy"])
}

private let source = #"{"id":"mx-1","title":"Task","folder":"/repo","worktreeBranch":"meridian/a","provider":"claude","state":"STATE","detail":"","reference":"","created":"","live":true,"nativeView":false,"terminals":[{"id":"mx-1","title":"Claude","provider":"claude","state":"STATE","detail":"DETAIL","live":true,"nativeView":false,"agents":[]}],"agents":[],"tasks":[],"links":[]}"#

@Test func checkpointsReloadWhenATurnEndsButNotOnEveryToolCall() throws {
    func key(_ state: String, _ detail: String) throws -> String {
        let json = source.replacingOccurrences(of: "STATE", with: state).replacingOccurrences(of: "DETAIL", with: detail)
        return Checkpoint.reloadKey(try JSONDecoder().decode(Meridian.Stream.self, from: Data(json.utf8)))
    }
    #expect(try key("Working", "Reading") == key("Working", "Editing"))
    #expect(try key("Working", "Editing") != key("Review", "Done"))
    // A short turn can start and finish between two refreshes.
    #expect(try key("Review", "Done") != key("Review", "Done again"))
}

@Test @MainActor func forkUsesTheStartActionAndPublishesTheNewWorkstream() async {
    let fork = source.replacingOccurrences(of: "mx-1", with: "mx-2").replacingOccurrences(of: "STATE", with: "Ready")
    let store = Store { args, _ in
        #expect(args == ["start", "checkpoint-fork", "mx-1", "3", "codex"])
        return Data(#"{"id":"mx-2","stream":\#(fork)}"#.utf8)
    }
    let result = await store.start(["checkpoint-fork", "mx-1", "3", "codex"])
    #expect(result?.id == "mx-2")
    #expect(store.rows.map(\.id) == ["mx-2"])
}
