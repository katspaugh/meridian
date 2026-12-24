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
