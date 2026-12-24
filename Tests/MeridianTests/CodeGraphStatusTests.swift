import Foundation
import Testing
@testable import Meridian

struct CodeGraphStatusTests {
    private func decodeStream(codeGraphJSON: String?) throws -> Meridian.Stream {
        let extra = codeGraphJSON.map { ", \"codeGraph\": \($0)" } ?? ""
        let json = """
        {
          "id": "mx-test",
          "title": "Code graph test",
          "folder": "/tmp/repo",
          "reference": "",
          "state": "Ready",
          "detail": "Ready",
          "created": "2026-12-24",
          "provider": "claude",
          "live": false,
          "nativeView": false,
          "terminals": [],
          "agents": [],
          "tasks": [],
          "links": [],
          "documents": []
          \(extra)
        }
        """
        return try JSONDecoder().decode(Meridian.Stream.self, from: Data(json.utf8))
    }

    @Test func decodesReadyStatus() throws {
        let stream = try decodeStream(codeGraphJSON: #"{"state":"ready","files":42,"symbols":910,"edges":2300,"languages":{"swift":20,"python":22},"updatedAt":1700000000}"#)
        #expect(stream.codeGraph == CodeGraphStatus(state: "ready", files: 42, symbols: 910, edges: 2300,
                                                    languages: ["swift": 20, "python": 22], updatedAt: 1700000000))
    }

    @Test func decodesIndexingStatus() throws {
        let stream = try decodeStream(codeGraphJSON: #"{"state":"indexing","files":0,"symbols":0}"#)
        #expect(stream.codeGraph?.state == "indexing")
        #expect(stream.codeGraph?.files == 0)
    }

    private func status(_ state: String, files: Int, symbols: Int, updatedAt: Double?) -> CodeGraphStatus {
        CodeGraphStatus(state: state, files: files, symbols: symbols, edges: 0, languages: ["swift": 2, "python": 1], updatedAt: updatedAt)
    }

    @Test func describesTheGraph() {
        #expect(status("ready", files: 1, symbols: 910, updatedAt: nil).summary == "1 file · 910 symbols")
        #expect(status("indexing", files: 0, symbols: 0, updatedAt: nil).summary == "Indexing…")
        let time = Date(timeIntervalSince1970: 1700000000).formatted(date: .abbreviated, time: .shortened)
        #expect(status("ready", files: 3, symbols: 1, updatedAt: 1700000000).tooltip
                == "python: 1, swift: 2 · Updated \(time) · Click refresh to rebuild the code graph")
    }

    @Test func aRebuildIsShownUntilANewerSnapshot() {
        let old = status("ready", files: 1, symbols: 1, updatedAt: 10), rebuilt = status("ready", files: 2, symbols: 2, updatedAt: 20)
        #expect(CodeGraphStatus.latest(rebuilt, old) == rebuilt)
        #expect(CodeGraphStatus.latest(rebuilt, status("ready", files: 3, symbols: 3, updatedAt: 30))?.files == 3)
        #expect(CodeGraphStatus.latest(nil, old) == old)
        #expect(CodeGraphStatus.latest(nil, nil) == nil)
    }

    @Test func absentOrMalformedStatusNeverBreaksStreamDecoding() throws {
        let absent = try decodeStream(codeGraphJSON: nil)
        #expect(absent.codeGraph == nil)
        let malformed = try decodeStream(codeGraphJSON: #"{"files":"not-a-number"}"#)
        #expect(malformed.codeGraph == nil)
    }
}
