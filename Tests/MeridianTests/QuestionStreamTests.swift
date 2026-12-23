import Foundation
import Testing
@testable import Meridian

private func stream(_ extra: [String: Any]) throws -> Meridian.Stream {
    let data: [String: Any] = [
        "id": "mx-q", "title": "Where is the cache?", "folder": "/repo", "provider": "claude", "state": "Review",
        "detail": "", "reference": "", "created": "", "live": true, "nativeView": false,
        "terminals": [], "agents": [], "tasks": [], "links": []
    ].merging(extra) { _, new in new }
    return try JSONDecoder().decode(Meridian.Stream.self, from: JSONSerialization.data(withJSONObject: data))
}

@Test func questionStreamsDecodeTheirKindAndLinks() throws {
    let question = try stream(["kind": "question", "builtAs": "mx-b"])
    #expect(question.isQuestion)
    #expect(question.builtAs == "mx-b")
    #expect(question.status(pulls: [:]).label == "Answered")
    let build = try stream(["kind": "build", "fromQuestion": "mx-q"])
    #expect(!build.isQuestion)
    #expect(build.fromQuestion == "mx-q")
    #expect(build.status(pulls: [:]).label == "Idle")
    // Lists from before question streams have no kind.
    #expect(try !stream([:]).isQuestion)
}

@Test func buildDraftDecodesTheBridgeDraft() throws {
    let json = #"{"folder":"/repo","provider":"codex","brief":"Build this, based on…"}"#
    let draft = try JSONDecoder().decode(BuildDraft.self, from: Data(json.utf8))
    #expect(draft.folder == "/repo" && draft.provider == "codex" && draft.question == nil)
}
