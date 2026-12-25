import Foundation
import Testing
@testable import Meridian

struct UnfinishedActionTests {
    private func decode(_ extra: String) throws -> Meridian.Stream {
        try JSONDecoder().decode(Meridian.Stream.self, from: Data("""
        {"id": "mx-1", "title": "Test", "folder": "/tmp/repo", "reference": "", "state": "Ready", "detail": "Ready",
         "created": "2026-12-25", "provider": "claude", "live": false, "nativeView": false, "terminals": [], "agents": [],
         "tasks": [], "links": [], "documents": []\(extra)}
        """.utf8))
    }

    @Test func decodesUnfinishedActions() throws {
        let line = "PR #12 was not merged: Head branch was modified."
        let stream = try decode(#", "unfinished": [{"key": "github-merge:12", "line": "\#(line)"}]"#)
        #expect(stream.unfinished.map(\.line) == [line])
        #expect(stream.unfinished.map(\.id) == ["github-merge:12"])
        #expect(try decode("").unfinished.isEmpty)
    }
}
