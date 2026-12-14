import Testing
@testable import Meridian

private func card(_ id: Int, revision: Int, head: String?, kind: String = "ready") -> ManagerMessage {
    ManagerMessage(id: id, revision: revision, time: 0, stream: "w1", terminal: "", kind: kind,
                   text: "PR #12 is ready to merge.", rule: "", seen: false, buttons: [], head: head)
}

@Test func readyKeyNamesTheHeadAndFallsBackToTheRevision() {
    #expect(card(7, revision: 3, head: "abc").readyNotificationID == "ready/7/abc")
    #expect(card(7, revision: 3, head: nil).readyNotificationID == "ready/7/3")
    #expect(card(7, revision: 3, head: "").readyNotificationID == "ready/7/3")
}

@Test func sameHeadAtANewRevisionDoesNotNotifyAgain() {
    let first = AttentionNotifications.readyToPost([card(7, revision: 3, head: "abc")], presented: [])
    #expect(first.post.map(\.id) == [7])
    let again = AttentionNotifications.readyToPost([card(7, revision: 4, head: "abc")],
                                                   presented: ["ready/7/abc"])
    #expect(again.post.isEmpty)
}

@Test func upgradeCarriesTheRevisionKeyToTheHeadKeyAndANewHeadStillNotifies() {
    // Before the upgrade, card 7 notified at revision 3 under its revision key.
    let upgraded = AttentionNotifications.readyToPost([card(7, revision: 3, head: "abc")], presented: ["ready/7/3"])
    #expect(upgraded.post.isEmpty)
    #expect(upgraded.presented == ["ready/7/3", "ready/7/abc"])
    // The next poll on the same head stays quiet; a push names a new head at a new revision and notifies once.
    #expect(AttentionNotifications.readyToPost([card(7, revision: 3, head: "abc")],
                                               presented: upgraded.presented).post.isEmpty)
    let pushed = AttentionNotifications.readyToPost([card(7, revision: 4, head: "def")], presented: upgraded.presented)
    #expect(pushed.post.map(\.readyNotificationID) == ["ready/7/def"])
    // A revision key for another revision or another card is not this card's history.
    #expect(AttentionNotifications.readyToPost([card(7, revision: 4, head: "def")],
                                               presented: ["ready/7/3", "ready/8/4"]).post.map(\.id) == [7])
}

@Test func headlessCardsKeepTheirRevisionKey() {
    let posted = AttentionNotifications.readyToPost([card(9, revision: 2, head: nil)], presented: [])
    #expect(posted.post.map(\.id) == [9])
    #expect(AttentionNotifications.readyToPost([card(9, revision: 2, head: nil)],
                                               presented: ["ready/9/2"]).post.isEmpty)
}

@Test func trimmingKeepsTheKeysOfCardsStillOnScreen() {
    let visible = [card(7, revision: 3, head: "abc"), card(1, revision: 1, head: nil, kind: "question")]
    // The visible card's key is the oldest of 251, so a plain newest-200 cut would drop it.
    let presented = ["ready/7/abc"] + (0..<250).map { "ready/\($0 + 100)/h" }
    let saved = AttentionNotifications.trimmedReadyKeys(presented, visible: visible)
    #expect(saved.count == 200)
    #expect(saved.contains("ready/7/abc"))
    #expect(Array(saved.dropLast()) == Array((0..<250).map { "ready/\($0 + 100)/h" }.suffix(199)))
    #expect(saved.last == "ready/7/abc")
    // The unchanged card stays quiet on the next poll across that boundary.
    #expect(AttentionNotifications.readyToPost(visible, presented: saved).post.isEmpty)
    // Without the card on screen, only the newest 200 remain.
    #expect(!AttentionNotifications.trimmedReadyKeys(presented, visible: []).contains("ready/7/abc"))
    #expect(AttentionNotifications.trimmedReadyKeys(["a", "b"], visible: visible) == ["a", "b"])
}
