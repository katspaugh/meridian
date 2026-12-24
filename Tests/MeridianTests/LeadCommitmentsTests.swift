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
    try JSONDecoder().decode(ManagerState.self, from: Data(managerStateJSON(commitments, asks: asks, briefing: briefing).utf8))
}

private func managerStateJSON(_ commitments: [String]?, asks: [String] = [], briefing: String = "") -> String {
    let ledger = commitments.map { "\"commitments\": [\($0.joined(separator: ","))]," } ?? ""
    return """
    {\(ledger) "bots": [], "paused": false, "briefingStale": false, "sweepDue": false, "briefing": "\(briefing)", "briefingTime": null,
     "asks": [\(asks.joined(separator: ","))], "events": [], "chat": [], "unseen": 0, "messages": [], "unread": 0}
    """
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
    #expect(Set(groups.needsYou.map(\.stream)) == ["mine", "taken"])
    #expect(Set(groups.onIt.map(\.stream)) == ["agent", "ci", "nobody"])
    #expect(Set(groups.waiting.map(\.stream)) == ["review", "release"])
    #expect(groups.closed.map(\.stream) == ["closed"])
}

@Test func aQuestionMovesARowToNeedsYou() throws {
    let groups = try groups(
        [rowJSON("asked", waitingOn: "reviewer"), rowJSON("finished", state: "done"), rowJSON("scouted")],
        asks: [askJSON(1, "asked", age: day), askJSON(2, "asked"), askJSON(3, "finished", age: 2 * day),
               askJSON(4, "scouted", bot: "scout")])
    #expect(groups.needsYou.map(\.stream) == ["finished", "asked"], "The question asked first comes first.")
    #expect(groups.needsYou.last?.asks.map(\.id) == [1, 2], "Both questions stay reachable from the one row.")
    #expect(groups.waiting.isEmpty)
    #expect(groups.closed.isEmpty)
    #expect(groups.onIt.map(\.stream) == ["scouted"], "Another bot's question does not move Lead's row.")
}

@Test func aQuestionWithoutARowIsStillShown() throws {
    let groups = try groups([rowJSON("known")], asks: [askJSON(1, "part"), askJSON(2, "part"), askJSON(3, "")])
    #expect(groups.needsYou.flatMap(\.asks).map(\.id) == [1, 2, 3])
    #expect(groups.needsYou.allSatisfy { $0.commitment == nil })
    #expect(Set(groups.needsYou.map(\.id)).count == 3, "Rows need ids of their own.")
    #expect(groups.onIt.map(\.stream) == ["known"])
}

@Test func aDroppedRowIsClosedAndCanBeGivenBack() throws {
    let dropped = try groups([rowJSON("gone", waitingOn: "owner", holder: "dropped", state: "dropped",
                                      updated: now.timeIntervalSince1970 - 30 * day)])
    #expect((dropped.needsYou + dropped.onIt + dropped.waiting).isEmpty)
    #expect(dropped.closed.map(\.id) == ["gone"])
    #expect(dropped.closed.first?.commitment?.holderChoices == [.lead])
    #expect(dropped.ownerActs.isEmpty)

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
    #expect(groups.onIt.map(\.stream) == ["sooner", "later"])
    #expect(groups.closed.map(\.stream) == ["latest", "first"], "Closed leaves out rows done over a week ago.")
}

@Test func rowSaysWhatItWaitsForAndWhen() throws {
    func row(_ json: String, asks: [String] = []) throws -> LeadRow {
        let groups = try groups([json], asks: asks)
        return try #require((groups.needsYou + groups.onIt + groups.waiting + groups.closed).first)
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

@Test func aWorkstreamNamedLikeAQuestionKeepsItsOwnRow() throws {
    let rows = try groups([rowJSON("ask-1")], asks: [askJSON(1, "part"), askJSON(2, "ask-1")]).needsYou
    #expect(rows.count == 2)
    #expect(rows.map(\.id) == ["ask:1", "ask-1"], "Rows with one id would unfold together.")
}

@Test func aRowWithoutAWorkstreamIsLeftOutButItsQuestionIsNot() throws {
    let state = try managerState([#"{"stream": null, "state": "open"}"#], asks: [askJSON(1, "")])
    let groups = LeadGroups(commitments: try #require(state.commitments), asks: state.asks, now: now)
    #expect(groups.onIt.isEmpty)
    #expect(groups.needsYou.map { $0.asks.map(\.id) } == [[1]])
    #expect(groups.needsYou.first?.commitment == nil, "The menu has no workstream to hand over.")
}

@Test func aRowHidesABlockedTaskOnlyWhenItTellsTheOwnerToAct() throws {
    let commitments = [rowJSON("mine", waitingOn: "owner"), rowJSON("asked", waitingOn: "ci"), rowJSON("agent"),
                       rowJSON("ci", waitingOn: "ci"), rowJSON("review", waitingOn: "reviewer"), rowJSON("taken", holder: "owner"),
                       rowJSON("closed", waitingOn: "owner", state: "done")]
    let ids = ["mine", "asked", "agent", "ci", "review", "taken", "closed", "unlisted"]
    let streams = ids.map { stream($0, $0, blockedTask: "Choose a name") }
    func shown(_ commitments: [String]?) throws -> [String] {
        ManagerQuestions(bot: "manager", state: try managerState(commitments, asks: [askJSON(1, "asked")]), now: now)
            .otherBlockers(in: streams).map(\.stream.id)
    }
    #expect(try shown(commitments) == ["agent", "ci", "review", "taken", "closed", "unlisted"])
    #expect(try shown(nil) == ["mine", "agent", "ci", "review", "taken", "closed", "unlisted"], "As before the ledger.")
}

@Test func onlyLeadWithALedgerGetsTheList() throws {
    let asks = [askJSON(1, "a"), askJSON(2, "a", bot: "scout")]
    func questions(_ bot: String, _ commitments: [String]?) throws -> ManagerQuestions {
        ManagerQuestions(bot: bot, state: try managerState(commitments, asks: asks), now: now)
    }
    guard case let .list(groups) = try questions("manager", [rowJSON("a")]) else { Issue.record("Lead has no list."); return }
    #expect(groups.needsYou.map { $0.asks.map(\.id) } == [[1]])
    for (bot, commitments, id) in [("manager", nil, 1), ("scout", [rowJSON("a")], 2), ("scout", nil, 2)] {
        guard case let .cards(cards) = try questions(bot, commitments) else { Issue.record("\(bot) lost its cards."); continue }
        #expect(cards.map(\.id) == [id])
    }
}

@MainActor @Test func setHolderCallsTheBridgeReloadsAndShowsARefusal() async throws {
    var calls = [[String]]()
    var refuse = false
    let store = ManagerStore(run: { args in
        calls.append(args)
        if args[0] == "manager-state" { return Data(managerStateJSON([rowJSON("mx-1", holder: "owner")]).utf8) }
        if refuse { throw NSError(domain: "Meridian", code: 1, userInfo: [NSLocalizedDescriptionKey: "Unknown command."]) }
        return Data()
    })
    for holder in [LeadHolder.owner, .lead, .dropped] {
        calls = []
        store.state = nil
        await store.setHolder(holder, for: "mx-1")
        #expect(calls == [["lead-holder", "mx-1", holder.rawValue], ["manager-state"]])
        #expect(store.state?.commitments?.first?.holder == "owner", "The list shows what the bridge says, not what was clicked.")
        #expect(store.failures["manager"] == nil)
    }
    refuse = true
    await store.setHolder(.dropped, for: "mx-1")
    #expect(store.failures["manager"] == "Unknown command.")
}

private let environment = ProcessInfo.processInfo.environment

private func stream(_ id: String, _ title: String, blockedTask: String? = nil) -> Meridian.Stream {
    let tasks = blockedTask.map {
        BeadsTask(id: id + ".1", title: $0, status: "blocked", notes: nil, blockedReason: nil, unblockAction: nil, waitingOn: "owner")
    }
    return Meridian.Stream(terminals: [], agents: [], tasks: tasks.map { [$0] } ?? [], links: [], pipeline: nil, documents: [],
                           provider: "claude", session: nil, terminalSocket: nil, sourceFolder: nil, worktreeBranch: nil,
                           primary: nil, linearQuestions: nil, live: false, nativeView: false, id: id, title: title,
                           folder: "/tmp", reference: "", state: "Working", detail: "", created: "")
}

/// The whole panel in an offscreen window. The bot is paused, so no terminal opens beside it.
@MainActor private struct Panel {
    let window: NSWindow
    let host: NSView
    let size = NSSize(width: 640, height: 760)

    init(_ store: ManagerStore, bot: String = "manager", streams: [Meridian.Stream], appearance: NSAppearance.Name = .aqua,
         openStream: @escaping (Meridian.Stream) -> Void = { _ in }) {
        let view = ManagerView(store: store, bot: SoulBot(id: bot, name: bot == "manager" ? "Lead" : "Scout",
                                                          description: "Watches comments.", enabled: false, due: false,
                                                          hasWorker: false, lastActivity: nil, errors: [], streams: []),
                               streams: streams, pulls: [:], openStream: openStream, openBlocker: { _, _ in }, appearance: nil)
        window = NSWindow(contentRect: NSRect(origin: NSPoint(x: -10000, y: -10000), size: size), styleMask: [.titled],
                          backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.appearance = NSAppearance(named: appearance)
        host = NSHostingView(rootView: view.frame(width: size.width, height: size.height)
            .background(Color(nsColor: .windowBackgroundColor)))
        window.contentView = host
        window.orderFront(nil)
        RunLoop.main.run(until: Date().addingTimeInterval(0.5))
    }

    private func event(_ type: NSEvent.EventType, _ point: NSPoint) throws -> NSEvent {
        try #require(NSEvent.mouseEvent(with: type, location: NSPoint(x: point.x, y: size.height - point.y), modifierFlags: [],
                                        timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: window.windowNumber,
                                        context: nil, eventNumber: 0, clickCount: 1, pressure: type == .leftMouseUp ? 0 : 1))
    }

    /// `point` is measured from the top left.
    func click(_ point: NSPoint) throws {
        for type in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
            window.sendEvent(try event(type, point))
            RunLoop.main.run(until: Date().addingTimeInterval(0.3))
        }
    }

    func menu(at point: NSPoint) throws -> NSMenu {
        let click = try event(.rightMouseDown, point)
        let target = try #require(host.hitTest(host.convert(click.locationInWindow, from: nil)))
        let menu = try #require(target.menu(for: click) ?? host.menu(for: click))
        menu.delegate?.menuNeedsUpdate?(menu)
        return menu
    }

    func picture() throws -> Data {
        let bitmap = try #require(host.bitmapImageRepForCachingDisplay(in: host.bounds))
        host.cacheDisplay(in: host.bounds, to: bitmap)
        return try #require(bitmap.representation(using: .png, properties: [:]))
    }
}

/// Draws the panel with example data. MERIDIAN_RENDER_DIR=folder runs this and keeps the pictures.
@MainActor @Test(.enabled(if: environment["MERIDIAN_RENDER_DIR"] != nil))
func panelDrawsTheListAndTheCardsItReplaces() throws {
    let folder = URL(fileURLWithPath: try #require(environment["MERIDIAN_RENDER_DIR"]))
    let now = Date(), time = now.timeIntervalSince1970
    let pull = "https://github.com/acme/app/pull/"
    let streams = [stream("mx-1", "Fix infinite splash when offline"), stream("mx-2", "Shorten the onboarding prompt"),
                   stream("mx-3", "Add dark mode to reports", blockedTask: "Choose the chart colours"),
                   stream("mx-4", "Recover interrupted photo uploads"), stream("mx-5", "Move reminders to the server"),
                   stream("mx-6", "Update the consent text"), stream("mx-7", "Speed up the search index"),
                   stream("mx-8", "Rename the export menu", blockedTask: "Choose the new menu name")]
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

    func draw(_ name: String, _ commitments: [String]? = nil, asks: [String], bot: String = "manager",
              _ appearance: NSAppearance.Name = .aqua, clicking point: NSPoint? = nil, opens: [String] = []) throws -> Data {
        let store = ManagerStore(run: { _ in throw CancellationError() })
        store.state = try managerState(commitments, asks: asks, briefing: briefing)
        var opened = [String]()
        let panel = Panel(store, bot: bot, streams: streams, appearance: appearance) { opened.append($0.id) }
        defer { panel.window.close() }
        if let point { try panel.click(point) }
        #expect(opened == opens)
        let picture = try panel.picture()
        try picture.write(to: folder.appendingPathComponent(name + ".png"))
        return picture
    }
    let question = NSPoint(x: 420, y: 165), plain = NSPoint(x: 420, y: 238)
    for (name, appearance) in [("light", NSAppearance.Name.aqua), ("dark", .darkAqua)] {
        let folded = try draw("list-" + name, rows, asks: asks, appearance)
        #expect(try draw("question-" + name, rows, asks: asks, appearance, clicking: question) != folded, "The question unfolds.")
    }
    _ = try draw("opened", rows, asks: asks, clicking: plain, opens: ["mx-3"])

    let cards = try draw("without-ledger", asks: asks)
    #expect(try draw("without-asks", asks: []) != cards, "Without a ledger Lead's questions are cards.")
    let other = try draw("other-bot", rows, asks: asks, bot: "scout")
    #expect(try draw("other-bot-without-ledger", asks: asks, bot: "scout") == other, "The ledger changes nothing for another bot.")
    #expect(try draw("other-bot-without-asks", rows, asks: [], bot: "scout") != other, "Its question is still a card.")
}

private let sources = URL(fileURLWithPath: environment["MERIDIAN_LEAD_SOURCES"] ?? URL(fileURLWithPath: #filePath)
    .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("Sources").path)

/// The row's own menu against the real bridge code on a temporary data folder: every choice, and the list after it.
/// Two things are answered here: the workstreams, which would need Beads, and the check that the app itself is calling.
/// MERIDIAN_LEAD_SOURCES names another checkout's Sources, for a bridge that is not merged here yet.
@MainActor @Test(.enabled(if: environment["MERIDIAN_UI_TESTS"] == "1"
                          && FileManager.default.fileExists(atPath: sources.appendingPathComponent("lead.py").path)))
func rowMenuHandsOverThroughTheRealBridge() async throws {
    let home = FileManager.default.temporaryDirectory.appendingPathComponent("lead-list-" + UUID().uuidString)
    try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: home) }
    let script = """
        import sys; sys.path.insert(0, sys.argv.pop(1)); import streams
        streams.called_by_app = lambda: True
        streams.streams = lambda **_: [dict(id="mx-1", title="Fix the splash", state="Working", folder="/x", repository="/x",
                                            terminals=[], tasks=[], links=[], agents=[])]
        with streams.database() as db:
            streams.manager_store.set_setting(db, "briefing", "Hello.")
        streams.main(*sys.argv[1:])
        """
    let path = sources.path
    let store = ManagerStore(run: { args in
        guard ["manager-state", "lead-holder"].contains(args[0]) else { throw CancellationError() }
        return try await Task.detached {
            let process = Process(), output = Pipe()
            process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
            process.arguments = ["-c", script, path] + args
            process.environment = ["MERIDIAN_HOME": home.path, "HOME": home.path, "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"]
            process.standardOutput = output
            try process.run()
            let data = output.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            guard process.terminationStatus == 0 else { throw CocoaError(.executableLoad) }
            return data
        }.value
    })
    #expect(await store.refresh(), "The real manager-state decodes: \(store.loadError ?? "")")
    func row() throws -> LeadCommitment { try #require(store.state?.commitments?.first) }
    #expect(try row().stream == "mx-1" && row().outcome == "Fix the splash" && row().project == "/x")
    #expect(try row().waitingOn == "agent" && !row().nextStep.isEmpty && row().checkAt != nil && row().updated > 0)
    #expect(try row().holder == "lead" && row().state == "open")

    let panel = Panel(store, streams: [stream("mx-1", "Fix the splash")])
    defer { panel.window.close() }
    func choose(_ title: String, from titles: [String], until done: () throws -> Bool) async throws {
        // The only row stays in one place: under the first heading.
        func current() throws -> NSMenu { try panel.menu(at: NSPoint(x: 420, y: 122)) }
        func shown(_ menu: NSMenu) -> [String] { menu.items.filter { !$0.isSeparatorItem }.map(\.title) }
        // The panel redraws a moment after the store changes, later still on a busy Mac.
        var menu = try current()
        for _ in 0..<100 where shown(menu) != titles {
            try await Task.sleep(for: .milliseconds(100))
            menu = try current()
        }
        #expect(shown(menu) == titles)
        menu.performActionForItem(at: try #require(menu.items.firstIndex { $0.title == title }))
        for _ in 0..<150 where try !done() { try await Task.sleep(for: .milliseconds(200)) }
        #expect(try done(), "\(title) reached the ledger and came back.")
        print("\(title): holder=\(try row().holder) state=\(try row().state)")
    }
    try await choose("I’ll take it", from: ["Open workstream", "I’ll take it", "Drop"]) { try row().holder == "owner" }
    try await choose("Give back to Lead", from: ["Open workstream", "Give back to Lead", "Drop"]) { try row().holder == "lead" }
    try await choose("Drop", from: ["Open workstream", "I’ll take it", "Drop"]) { try row().state == "dropped" }
    #expect(LeadGroups(commitments: try #require(store.state?.commitments), asks: [], now: Date()).onIt.isEmpty)
    // The row is folded away under Closed now; its menu makes this call.
    #expect(try row().holderChoices == [.lead])
    await store.setHolder(.lead, for: "mx-1")
    #expect(try row().state == "open" && row().holder == "lead")
    #expect(store.failures.isEmpty)
}
