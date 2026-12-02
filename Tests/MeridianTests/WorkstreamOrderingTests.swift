import Foundation
import Testing
@testable import Meridian

private func row(_ id: String, project: String, message: Double? = nil) throws -> Meridian.Stream {
    var data: [String: Any] = [
        "id": id, "title": id, "folder": project, "provider": "codex", "state": "Working",
        "detail": "", "reference": "", "created": "", "live": true, "nativeView": false,
        "terminals": [], "agents": [], "tasks": [], "links": []
    ]
    data["lastUserMessage"] = message
    return try JSONDecoder().decode(Meridian.Stream.self, from: JSONSerialization.data(withJSONObject: data))
}

@Test func latestMessagePromotesWorkstreamWithinItsProject() throws {
    let a = try row("a", project: "/Alpha")
    let b = try row("b", project: "/Beta", message: 20)
    let c = try row("c", project: "/Beta")
    let d = try row("d", project: "/Delta")
    let e = try row("e", project: "/Beta")
    func order(_ rows: [Meridian.Stream]) -> [[String]] {
        WorkstreamProject.group(rows).map { $0.streams.map(\.id) }
    }
    #expect(order([d, e, c, a, b]) == [["a"], ["b", "e", "c"], ["d"]])
    var newest = a
    newest.lastUserMessage = 30
    #expect(order([d, e, c, newest, b]) == [["a"], ["b", "e", "c"], ["d"]])
    var followup = c
    followup.lastUserMessage = 40
    #expect(order([d, e, followup, newest, b]) == [["a"], ["c", "b", "e"], ["d"]])
}
