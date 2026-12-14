import Foundation
import Testing
@testable import Meridian

private func card(_ id: Int, revision: Int, head: String?, kind: String = "ready", pull: String? = nil) -> ManagerMessage {
    ManagerMessage(id: id, revision: revision, time: 0, stream: "w1", terminal: "", kind: kind,
                   text: "PR #12 is ready to merge.", rule: "", seen: false, buttons: [], head: head, pull: pull)
}

@Test func twoPullRequestsOnOneCommitGetTwoKeysInTheSameRow() {
    let first = card(7, revision: 3, head: "abc", pull: "https://github.com/o/r/pull/12")
    let second = card(7, revision: 4, head: "abc", pull: "https://github.com/o/r/pull/13")
    #expect(first.readyNotificationID == "ready/7/https://github.com/o/r/pull/12/abc")
    #expect(first.readyNotificationID != second.readyNotificationID)
    // A text or button refresh of the same pull request and head keeps the key.
    #expect(card(7, revision: 5, head: "abc", pull: "https://github.com/o/r/pull/12").readyNotificationID == first.readyNotificationID)
}

@Test func readyCardDecodesItsPullRequestFromManagerState() throws {
    let json = #"{"id":7,"revision":3,"time":0,"stream":"w1","terminal":"","kind":"ready","text":"t","rule":"","seen":false,"buttons":[],"head":"abc","pull":"https://github.com/o/r/pull/12"}"#
    let message = try JSONDecoder().decode(ManagerMessage.self, from: Data(json.utf8))
    #expect(message.pull == "https://github.com/o/r/pull/12")
    #expect(message.readyNotificationID == "ready/7/https://github.com/o/r/pull/12/abc")
}

@Test func readyKeyNamesTheHeadAndFallsBackToTheRevisionWithoutOne() {
    #expect(card(7, revision: 3, head: "abc").readyNotificationID == "ready/7/abc")
    #expect(card(7, revision: 4, head: "abc").readyNotificationID == "ready/7/abc")
    #expect(card(7, revision: 3, head: nil).readyNotificationID == "ready/7/3")
    #expect(card(7, revision: 3, head: "").readyNotificationID == "ready/7/3")
}

@Test func visibleCardKeySurvivesTwoHundredNewerKeys() {
    let visible = [card(7, revision: 3, head: "abc"), card(1, revision: 1, head: nil, kind: "question")]
    let newer = (0..<200).map { "ready/\($0 + 100)/h" }
    // The visible card's key is the oldest of 201, so a plain newest-200 cut would drop it.
    let saved = AttentionNotifications.trimmedReadyKeys(["ready/7/abc"] + newer, visible: visible)
    #expect(saved.count == 200)
    #expect(saved.last == "ready/7/abc")
    #expect(Array(saved.dropLast()) == Array(newer.suffix(199)))
    // Without the card on screen, only the newest 200 remain; under the limit, nothing is dropped.
    #expect(AttentionNotifications.trimmedReadyKeys(["ready/7/abc"] + newer, visible: []) == newer)
    #expect(AttentionNotifications.trimmedReadyKeys(["a", "b"], visible: visible) == ["a", "b"])
}
