import Testing
@testable import Meridian

private func card(_ id: Int, revision: Int, head: String?, kind: String = "ready") -> ManagerMessage {
    ManagerMessage(id: id, revision: revision, time: 0, stream: "w1", terminal: "", kind: kind,
                   text: "PR #12 is ready to merge.", rule: "", seen: false, buttons: [], head: head)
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
