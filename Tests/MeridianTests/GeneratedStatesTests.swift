import Foundation
import Testing
@testable import Meridian

@Test func unknownWordsArePreserved() throws {
    // A newer Meridian may write a word this version does not know: it is shown as it is, never a failure.
    let state = AgentState(word: "Sleeping")
    #expect(state == .unknown("Sleeping"))
    #expect(state.word == "Sleeping")
    #expect(!AgentState.known.contains(state))
    let decoded = try JSONDecoder().decode([AgentState].self, from: Data(#"["Sleeping", "Needs you"]"#.utf8))
    #expect(decoded == [.unknown("Sleeping"), .needsYou])
    let encoded = try JSONEncoder().encode(decoded)
    #expect(String(decoding: encoded, as: UTF8.self) == #"["Sleeping","Needs you"]"#)
    #expect(ReviewStatus(word: "Paused").word == "Paused")
}

@Test func everyKnownWordRoundTrips() {
    for state in AgentState.known {
        #expect(AgentState(word: state.word) == state)
        if case .unknown = state { Issue.record("\(state.word) is listed as known") }
    }
    for status in ReviewStatus.known {
        #expect(ReviewStatus(word: status.word) == status)
    }
    #expect(AgentState.needsYou.word == "Needs you")
    #expect(AgentState.unknown("Working") == .working)
    #expect(Set([AgentState.unknown("Working"), .working]).count == 1)
    #expect(StateReason(rawValue: "error") == .error)
    #expect(StateReason(rawValue: "sleeping") == nil)
}

/// Labels for people that happen to equal a state word, by file and the line's text. Everything else that compares,
/// assigns or switches over a state uses AgentState, ReviewStatus or PullAttention.
private let labels: [String: Set<String>] = [
    "AttentionNotifications.swift": [
        #"content.subtitle = stream.terminals.contains { $0.id == id && $0.failed == true } ? "Agent error" : "Needs you""#,
    ],
    "ManagerStore.swift": [#"Button("Review", action: openRetro).buttonStyle(.borderedProminent)"#],
    "LeadCommitments.swift": [#"section("Needs you", groups.needsYou)"#],
    "SetupSheet.swift": [#"Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityLabel("Ready")"#],
    "StreamStatus.swift": [
        #"if isWorking { return make(.working, "Working", detail) }"#,
        #"? make(.idle, "Answered", "The answer is ready in the conversation.")"#,
    ],
    "WorkflowModel.swift": [#"case .review: "Review""#, #"case .answered: "Answered""#, #"case .merged, .answered: "Done""#],
    "WorkflowPanels.swift": [#"WorkflowStat("Changes requested", review.changesRequested)"#],
]

/// "File:line: word" for each string literal in the app's Swift that is a state word, outside comments and labels.
func stateLiterals(in folder: URL) throws -> [String] {
    let words = Set(AgentState.known.map(\.word) + ReviewStatus.known.map(\.word) + PullAttention.allCases.map(\.rawValue))
    let literal = try Regex(#""((?:[^"\\]|\\.)*)""#)
    var found: [String] = []
    let files = try FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: nil)
        .filter { $0.pathExtension == "swift" && $0.lastPathComponent != "GeneratedStates.swift" }
        .sorted { $0.lastPathComponent < $1.lastPathComponent }
    for file in files {
        let name = file.lastPathComponent
        for (number, line) in try String(contentsOf: file, encoding: .utf8).components(separatedBy: "\n").enumerated() {
            let text = line.trimmingCharacters(in: .whitespaces)
            if text.hasPrefix("//") || labels[name]?.contains(text) == true { continue }
            // A comment after the code: the scan reads only what comes before it.
            let code = text.range(of: " // ").map { String(text[..<$0.lowerBound]) } ?? text
            for match in code.matches(of: literal) {
                let word = String(code[match.range].dropFirst().dropLast())
                if words.contains(word) { found.append("\(name):\(number + 1): \(word)") }
            }
        }
    }
    return found
}

@Test func noStateWordIsALiteralInTheApp() throws {
    let sources = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appending(path: "../../Sources").standardized
    let found = try stateLiterals(in: sources)
    #expect(found.isEmpty, "use AgentState, ReviewStatus or PullAttention:\n\(found.joined(separator: "\n"))")
}

@Test func theScanFindsAComparedWord() throws {
    let folder = FileManager.default.temporaryDirectory.appending(path: "state-scan-\(UUID().uuidString)")
    try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: folder) }
    try """
    // "Working" in a comment is fine.
    if terminal.state == "Needs you" { return }
    let busy = ["Working", "Review"] // "Done" after the code is a comment too.
    let text = "Working on it."
    """.write(to: folder.appending(path: "Sample.swift"), atomically: true, encoding: .utf8)
    #expect(try stateLiterals(in: folder) == ["Sample.swift:2: Needs you", "Sample.swift:3: Working", "Sample.swift:3: Review"])
}
