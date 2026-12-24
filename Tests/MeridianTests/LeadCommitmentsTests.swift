import AppKit
import Foundation
import SwiftUI
import Testing
@testable import Meridian

/// Thursday 24 December 2026, 11:00 in Berlin.
private let now = Date(timeIntervalSince1970: 1_798_106_400)
private let day = 86_400.0

private var berlin: Calendar {
    var calendar = Calendar(identifier: .gregorian)
    calendar.timeZone = TimeZone(identifier: "Europe/Berlin")!
    calendar.locale = Locale(identifier: "en_GB")
    return calendar
}

/// One row with the exact keys of lead.commitments.
private func rowJSON(_ stream: String, waitingOn: String = "agent", waitingFor: String = "", nextStep: String = "Look over where this stands.",
                     subject: String = "", outcome: String = "It is merged.", checkAt: String = "1798107600", holder: String = "lead",
                     hold: String = "", state: String = "open", result: String = "", updated: Double = 1_798_100_000) -> String {
    """
    {"stream": "\(stream)", "project": "/example/acme", "subject": "\(subject)", "outcome": "\(outcome)",
     "waitingOn": "\(waitingOn)", "waitingFor": "\(waitingFor)", "nextStep": "\(nextStep)", "checkAt": \(checkAt),
     "holder": "\(holder)", "hold": "\(hold)", "state": "\(state)", "result": "\(result)", "updated": \(updated)}
    """
}

private func askJSON(_ id: Int, _ stream: String, bot: String = "manager", age: Double = 0,
                     summary: String = "Approve it?", options: String = "[]",
                     recommendation: String = "", asOf now: Date = now) -> String {
    """
    {"id": \(id), "time": \(now.timeIntervalSince1970 - age), "bot": "\(bot)", "stream": "\(stream)", "terminal": "t1",
     "summary": "\(summary)", "recommendation": "\(recommendation)", "options": \(options)}
    """
}

/// manager-state as the bridge prints it. Without `commitments` it is what an older bridge prints.
private func managerState(_ commitments: [String]?, asks: [String] = [], briefing: String = "") throws -> ManagerState {
    let ledger = commitments.map { "\"commitments\": [\($0.joined(separator: ","))]," } ?? ""
    let json = """
    {\(ledger) "bots": [], "paused": false, "briefingStale": false, "sweepDue": false, "briefing": "\(briefing)", "briefingTime": null,
     "asks": [\(asks.joined(separator: ","))], "events": [], "chat": [], "unseen": 0, "messages": [], "unread": 0}
    """
    return try JSONDecoder().decode(ManagerState.self, from: Data(json.utf8))
}

private func groups(_ commitments: [String], asks: [String] = []) throws -> LeadGroups {
    let state = try managerState(commitments, asks: asks)
    return LeadGroups(commitments: try #require(state.commitments), asks: state.asks, now: now)
}

@Test func groupsFollowTheWait() throws {
    let groups = try groups([
        rowJSON("mine", waitingOn: "owner"), rowJSON("taken", holder: "owner"),
        rowJSON("agent", waitingOn: "agent"), rowJSON("ci", waitingOn: "ci"), rowJSON("nobody", waitingOn: "nobody"),
        rowJSON("review", waitingOn: "reviewer"), rowJSON("release", waitingOn: "other"),
        rowJSON("closed", waitingOn: "owner", state: "done", result: "Workstream completed.")])
    #expect(Set(groups.needsYou.map(\.id)) == ["mine", "taken"])
    #expect(Set(groups.onIt.map(\.id)) == ["agent", "ci", "nobody"])
    #expect(Set(groups.waiting.map(\.id)) == ["review", "release"])
    #expect(groups.done.map(\.id) == ["closed"])
}

@Test func aQuestionMovesARowToNeedsYou() throws {
    let groups = try groups(
        [rowJSON("asked", waitingOn: "reviewer"), rowJSON("finished", state: "done"), rowJSON("scouted")],
        asks: [askJSON(1, "asked", age: day), askJSON(2, "asked"), askJSON(3, "finished", age: 2 * day),
               askJSON(4, "scouted", bot: "scout")])
    #expect(groups.needsYou.map(\.id) == ["finished", "asked"], "The question asked first comes first.")
    #expect(groups.needsYou.last?.asks.map(\.id) == [1, 2], "Both questions stay reachable from the one row.")
    #expect(groups.waiting.isEmpty)
    #expect(groups.done.isEmpty)
    #expect(groups.onIt.map(\.id) == ["scouted"], "Another bot's question does not move Lead's row.")
}

@Test func aQuestionWithoutARowIsStillShown() throws {
    let groups = try groups([rowJSON("known")], asks: [askJSON(1, "part"), askJSON(2, "part"), askJSON(3, "")])
    #expect(groups.needsYou.flatMap(\.asks).map(\.id) == [1, 2, 3])
    #expect(groups.needsYou.allSatisfy { $0.commitment == nil })
    #expect(Set(groups.needsYou.map(\.id)).count == 3, "Rows need ids of their own.")
    #expect(groups.onIt.map(\.id) == ["known"])
}

@Test func droppedRowsAreHidden() throws {
    let hidden = try groups([rowJSON("gone", waitingOn: "owner", holder: "dropped", state: "dropped")])
    #expect((hidden.needsYou + hidden.onIt + hidden.waiting + hidden.done).isEmpty)
    #expect(hidden.streams.isEmpty)

    // An agent can still ask for permission there. The list replaced the cards, so the question has to show.
    let asked = try groups([rowJSON("gone", state: "dropped")], asks: [askJSON(1, "gone")])
    #expect(asked.needsYou.flatMap(\.asks).map(\.id) == [1])
    #expect(asked.needsYou.first?.commitment == nil)
}

@Test func stateWithoutCommitmentsDecodes() throws {
    let older = try managerState(nil, asks: [askJSON(1, "a")])
    #expect(older.commitments == nil)
    #expect(older.asks.count == 1)

    let row = try #require(try managerState([rowJSON("mx-1", waitingOn: "reviewer", waitingFor: "approval on PR 7",
                                                     hold: "Wait for the release.")]).commitments?.first)
    #expect(row.id == "mx-1" && row.project == "/example/acme" && row.outcome == "It is merged.")
    #expect(row.waitingOn == "reviewer" && row.waitingFor == "approval on PR 7" && row.nextStep == "Look over where this stands.")
    #expect(row.checkAt == 1_798_107_600 && row.holder == "lead" && row.hold == "Wait for the release.")
    #expect(row.state == "open" && row.result.isEmpty && row.updated == 1_798_100_000)
}

/// The whole state is decoded at once, so one odd row would otherwise blank every bot.
@Test func anOddFieldDoesNotFailTheWholeState() throws {
    let state = try managerState([#"{"stream": "mx-1", "checkAt": "soon", "hold": null, "result": 3, "later": 1}"#])
    let row = try #require(state.commitments?.first)
    #expect(row.id == "mx-1" && row.checkAt == nil && row.hold.isEmpty && row.result.isEmpty)
    #expect(LeadGroups(commitments: [row], asks: [], now: now).onIt.count == 1)
}

@Test func openRowsAreOrderedByTheNextLookAndDoneRowsByTheLatest() throws {
    let groups = try groups([
        rowJSON("later", checkAt: "1798200000"), rowJSON("sooner", checkAt: "1798107600"),
        rowJSON("first", state: "done", updated: now.timeIntervalSince1970 - 2 * day),
        rowJSON("latest", state: "done", updated: now.timeIntervalSince1970 - 60),
        rowJSON("old", state: "done", updated: now.timeIntervalSince1970 - 8 * day)])
    #expect(groups.onIt.map(\.id) == ["sooner", "later"])
    #expect(groups.done.map(\.id) == ["latest", "first"], "Done this week leaves out older rows.")
    #expect(groups.streams == ["later", "sooner", "first", "latest"])
}

@Test func rowSaysWhatItWaitsForAndWhen() throws {
    func row(_ json: String, asks: [String] = []) throws -> LeadRow {
        let groups = try groups([json], asks: asks)
        return try #require((groups.needsYou + groups.onIt + groups.waiting + groups.done).first)
    }
    func timing(_ row: LeadRow) -> String { row.timing(now: now, calendar: berlin) }

    #expect(try row(rowJSON("a", waitingFor: "approval on PR 7")).detail == "approval on PR 7")
    #expect(try row(rowJSON("a")).detail == "Look over where this stands.")
    #expect(try row(rowJSON("a", waitingFor: "x"), asks: [askJSON(1, "a", summary: "Which one?")]).detail == "Which one?")
    #expect(try row(rowJSON("a", state: "done", result: "Merged.")).detail == "Merged.")
    #expect(try row(rowJSON("a", state: "done")).detail == "It is merged.")

    #expect(try timing(row(rowJSON("a", checkAt: "1798107600"))) == "next look 11:20")
    #expect(try timing(row(rowJSON("a", checkAt: "1798452000"))) == "next look Mon")
    #expect(try timing(row(rowJSON("a", checkAt: "1798106000"))) == "next look due")
    #expect(try timing(row(rowJSON("a", checkAt: "null"))) == "")
    #expect(try timing(row(rowJSON("a", holder: "owner"))) == "yours", "Lead does not look at a row the owner took.")
    #expect(try timing(row(rowJSON("a"), asks: [askJSON(1, "a", age: 3600)])) == "asked today")
    #expect(try timing(row(rowJSON("a"), asks: [askJSON(1, "a", age: 12 * 3600)])) == "asked yesterday")
    #expect(try timing(row(rowJSON("a"), asks: [askJSON(1, "a", age: 2 * day), askJSON(2, "a")])) == "asked 2 days ago")
    #expect(try timing(row(rowJSON("a", state: "done", updated: now.timeIntervalSince1970 - 3 * day))) == "3 days ago")

    #expect(try row(rowJSON("a", subject: "https://github.com/acme/app/pull/2771")).pullRequest == "PR 2771")
    #expect(try row(rowJSON("a", subject: "https://linear.app/acme/issue/ENG-1/title")).pullRequest == nil)
}

@Test func rowMenuFollowsTheHolder() throws {
    func choices(_ json: String) throws -> [LeadHolder] {
        try #require(try managerState([json]).commitments?.first).holderChoices
    }
    #expect(try choices(rowJSON("a")) == [.owner, .dropped])
    #expect(try choices(rowJSON("a", holder: "owner")) == [.lead, .dropped])
    #expect(try choices(rowJSON("a", state: "done")) == [])
    #expect([LeadHolder.lead, .owner, .dropped].map(\.label) == ["Give back to Lead", "I’ll take it", "Drop"])
}

@MainActor @Test func rowMenuCallsLeadHolderAndShowsARefusal() async throws {
    var calls = [[String]]()
    var refuse = false
    let store = ManagerStore(bridge: { args in
        calls.append(args)
        if refuse && args[0] == "lead-holder" {
            throw NSError(domain: "Meridian", code: 1, userInfo: [NSLocalizedDescriptionKey: "Unknown command."])
        }
        return Data()
    })
    for holder in [LeadHolder.owner, .lead, .dropped] {
        calls = []
        await store.setHolder(holder, for: "mx-1")
        #expect(calls == [["lead-holder", "mx-1", holder.rawValue], ["manager-state"]], "The list reloads after a change.")
        #expect(store.failures["manager"] == nil)
    }
    refuse = true
    await store.setHolder(.dropped, for: "mx-1")
    #expect(store.failures["manager"] == "Unknown command.")
}

/// The panel itself with example data, offscreen. The bot is paused, so no terminal opens beside it, and the bridge is
/// answered here. MERIDIAN_RENDER_DIR=folder keeps the pictures. Returns the workstreams a click opened.
@MainActor @discardableResult private func render(_ state: ManagerState, bot: String = "manager", _ appearance: NSAppearance.Name, _ name: String,
                               clicking point: NSPoint? = nil) throws -> [String] {
    let folder = try #require(ProcessInfo.processInfo.environment["MERIDIAN_RENDER_DIR"])
    let titles = ["mx-1": "Fix infinite splash when offline", "mx-2": "Shorten the onboarding prompt", "mx-3": "Add dark mode to reports",
                  "mx-4": "Recover interrupted photo uploads", "mx-5": "Move reminders to the server", "mx-6": "Update the consent text",
                  "mx-7": "Speed up the search index", "mx-8": "Rename the export menu"]
    let streams = titles.map { id, title in
        Meridian.Stream(terminals: [], agents: [], tasks: id == "mx-8" ? [
            BeadsTask(id: "mx-8.1", title: "Choose the new menu name", status: "blocked", notes: nil, blockedReason: nil,
                      unblockAction: nil, waitingOn: "owner")] : [], links: [], pipeline: nil, documents: [], provider: "claude",
                        session: nil, terminalSocket: nil, sourceFolder: nil, worktreeBranch: nil, primary: nil, linearQuestions: nil,
                        live: false, nativeView: false, id: id, title: title, folder: "/tmp", reference: "", state: "Working",
                        detail: "", created: "")
    }
    var opened = [String]()
    let store = ManagerStore(bridge: { _ in throw CancellationError() })
    store.state = state
    let view = ManagerView(store: store, bot: SoulBot(id: bot, name: bot == "manager" ? "Lead" : "Scout", description: "Watches comments.",
                                                      enabled: false, due: false, hasWorker: false, lastActivity: nil, errors: [], streams: []),
                           streams: streams, pulls: [:], openStream: { opened.append($0.id) }, openBlocker: { _, _ in }, appearance: nil)
    let size = NSSize(width: 640, height: 700)
    let window = NSWindow(contentRect: NSRect(origin: NSPoint(x: -10000, y: -10000), size: size), styleMask: [.titled],
                          backing: .buffered, defer: false)
    window.isReleasedWhenClosed = false
    window.appearance = NSAppearance(named: appearance)
    let host = NSHostingView(rootView: view.frame(width: size.width, height: size.height)
        .background(Color(nsColor: .windowBackgroundColor)))
    window.contentView = host
    window.orderFront(nil)
    defer { window.close() }
    RunLoop.main.run(until: Date().addingTimeInterval(0.5))
    if let point {
        for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
            window.sendEvent(try #require(NSEvent.mouseEvent(
                with: type, location: NSPoint(x: point.x, y: size.height - point.y), modifierFlags: [],
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber, context: nil,
                eventNumber: 0, clickCount: 1, pressure: type == .leftMouseDown ? 1 : 0)))
            RunLoop.main.run(until: Date().addingTimeInterval(0.3))
        }
    }
    let bitmap = try #require(host.bitmapImageRepForCachingDisplay(in: host.bounds))
    host.cacheDisplay(in: host.bounds, to: bitmap)
    try #require(bitmap.representation(using: .png, properties: [:]))
        .write(to: URL(fileURLWithPath: folder).appendingPathComponent(name + ".png"))
    return opened
}

@MainActor @Test(.enabled(if: ProcessInfo.processInfo.environment["MERIDIAN_RENDER_DIR"] != nil))
func panelDrawsTheListAndTheCardsItReplaces() throws {
    let now = Date(), time = now.timeIntervalSince1970
    let pull = "https://github.com/acme/app/pull/"
    let rows = [
        rowJSON("mx-1", waitingOn: "owner", waitingFor: "your approval", subject: pull + "2771", checkAt: "\(time + 3600)"),
        rowJSON("mx-2", checkAt: "\(time + 900)"),
        rowJSON("mx-3", waitingOn: "ci", waitingFor: "checks to finish", subject: pull + "2808", checkAt: "\(time + 900)"),
        rowJSON("mx-4", waitingFor: "the agent to push its fix", checkAt: "\(time + 1800)"),
        rowJSON("mx-5", waitingOn: "reviewer", waitingFor: "a second review of the migration", subject: pull + "2745",
                checkAt: "\(time + 3 * day)", hold: "Wait until the release is out."),
        rowJSON("mx-6", waitingOn: "other", waitingFor: "the legal team’s wording", checkAt: "\(time + 2 * day)"),
        rowJSON("mx-7", state: "done", result: "Merged.", updated: time - day)]
    let asks = [
        askJSON(1, "mx-1", age: 2 * day, summary: "Approve the fix on GitHub? The checks are green.", asOf: now),
        askJSON(2, "mx-2", summary: "How much of the prompt edit stays?",
                options: #"["Only the shorter opening", "All of it"]"#, recommendation: "Only the shorter opening", asOf: now),
        askJSON(3, "mx-4", bot: "scout", summary: "A comment asks for a retry limit. Add one?", asOf: now)]
    let briefing = "The splash fix is ready and waits for you."
    let withList = try managerState(rows, asks: asks, briefing: briefing)
    let withCards = try managerState(nil, asks: asks, briefing: briefing)
    for (name, appearance) in [("light", NSAppearance.Name.aqua), ("dark", .darkAqua)] {
        try render(withList, appearance, "list-" + name)
        try render(withList, appearance, "question-" + name, clicking: NSPoint(x: 420, y: 165))
    }
    #expect(try render(withList, .aqua, "opened", clicking: NSPoint(x: 420, y: 238)) == ["mx-3"], "A row opens its workstream.")
    try render(withCards, .aqua, "without-ledger")
    try render(withList, bot: "scout", .aqua, "other-bot")
}
