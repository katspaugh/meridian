import Foundation
import Testing
@testable import Meridian

private func row(_ id: String, title: String = "Stream") -> String {
    #"{"id":"\#(id)","title":"\#(title)","folder":"/repo","provider":"codex","state":"Ready","detail":"","reference":"","created":"","live":true,"nativeView":false,"terminals":[],"agents":[],"tasks":[],"links":[]}"#
}

private func managerState(due: Bool = false, briefing: String = "") -> String {
    #"{"bots":[{"id":"reviewer","name":"Reviewer","description":"","enabled":true,"due":\#(due),"hasWorker":true,"lastActivity":null,"errors":[],"streams":[]}],"paused":false,"briefingStale":false,"sweepDue":false,"briefing":"\#(briefing)","briefingTime":null,"asks":[],"events":[],"chat":[],"unseen":0,"messages":[],"unread":0}"#
}

private func snapshot(_ ids: [String], built: Double, manager: String? = managerState(), version: Int = 1) -> String {
    #"{"type":"snapshot","version":\#(version),"built":\#(built),"order":[\#(ids.map { "\"\($0)\"" }.joined(separator: ","))],"streams":[\#(ids.map { row($0) }.joined(separator: ","))],"manager":\#(manager ?? "null")}"# + "\n"
}

@MainActor private final class FakeProcess: FeedProcess {
    private let reader = FeedReader()
    private var onLines: (@MainActor ([FeedLine]) -> Void)?
    var onExit: (@MainActor () -> Void)?
    var stopped = false
    /// What the process does when the app asks for rows.
    var onAsk: (@MainActor () -> Void)?
    func ask() { onAsk?() }
    func start(onLines: @escaping @MainActor ([FeedLine]) -> Void, onExit: @escaping @MainActor () -> Void) throws {
        self.onLines = onLines
        self.onExit = onExit
    }
    func stop() { stopped = true }
    func send(_ text: String) { send(Data(text.utf8)) }
    func send(_ data: Data) { onLines?(reader.read(data)) }
    func exit() { onExit?() }
}

/// A feed over fake processes and a clock the test moves; bridge calls are recorded, never run.
@MainActor private final class Harness {
    var now: Double = 1_000_000
    var calls = [String]()
    var processes = [FakeProcess]()
    var listed = [String]()
    /// Set to hold the next list call until the test resumes it.
    var holdList = false
    var heldList: CheckedContinuation<Void, Never>?
    /// Set to hold the next manager-state call, or to make bot runs fail.
    var holdManager = false
    var heldManager: CheckedContinuation<Void, Never>?
    var botsFail = false
    var managerFails = false
    /// Whether the states manager-state returns call the bot due.
    var managerDue = false
    /// Whether each process was started without `meridian feed`.
    var alone = [Bool]()
    var listFails = false
    lazy var store = Store(run: { [unowned self] args, _ in
        calls.append(args[0])
        if args[0] == "start" { return Data(#"{"id":"mx-new","stream":\#(row("mx-new"))}"#.utf8) }
        if args[0] == "list", listFails { throw SetupError.toolsMissing }
        if holdList { await withCheckedContinuation { heldList = $0 } }
        return Data("[\(listed.map { row($0) }.joined(separator: ","))]".utf8)
    }, clock: { [unowned self] in now })
    lazy var manager = ManagerStore(run: { [unowned self] args in
        calls.append(args[0])
        if args[0] == "bot-run", botsFail { throw SetupError.toolsMissing }
        if args[0] == "manager-state", holdManager { await withCheckedContinuation { heldManager = $0 } }
        if args[0] == "manager-state", managerFails { throw SetupError.toolsMissing }
        return Data((args[0] == "manager-state" ? managerState(due: managerDue, briefing: "polled") : "{}").utf8)
    }, clock: { [unowned self] in now })
    lazy var feed = SnapshotFeed(store: store, manager: manager, clock: { [unowned self] in Date(timeIntervalSince1970: now) },
                                 makeProcess: { [unowned self] in
        alone.append($0)
        let process = FakeProcess()
        processes.append(process)
        return process
    })
    var date: Date { Date(timeIntervalSince1970: now) }
    var process: FakeProcess { processes.last! }

    func tick(after seconds: Double = 0) {
        now += seconds
        feed.tick(now: date)
    }
}

@MainActor @Test func snapshotsReachBothStores() {
    let h = Harness()
    h.tick()
    #expect(h.processes.count == 1 && !h.feed.isLive)
    h.process.send(snapshot(["mx-a", "mx-b"], built: h.now))
    #expect(h.store.rows.map(\.id) == ["mx-a", "mx-b"])
    #expect(h.manager.state?.bots.map(\.id) == ["reviewer"])
    #expect(h.feed.isLive && h.calls.isEmpty)
    // An error from watch shows like a failed list, once no rows have come for ten seconds, and the next snapshot clears it.
    h.process.send(#"{"type":"error","source":"streams","message":"Dolt is busy"}"# + "\n")
    h.process.send(#"{"type":"error","source":"manager","message":"bad bot"}"# + "\n")
    #expect(h.store.loadError.isEmpty && h.manager.loadError == "bad bot")
    h.tick(after: 10)
    #expect(h.store.loadError == "Dolt is busy" && h.store.rows.map(\.id) == ["mx-a", "mx-b"])
    h.process.send(snapshot(["mx-a"], built: h.now + 1))
    #expect(h.store.loadError.isEmpty && h.manager.loadError == nil)
    // A snapshot without a Manager state leaves the last one.
    h.process.send(snapshot(["mx-a"], built: h.now + 2, manager: nil))
    #expect(h.manager.state != nil)
}

@MainActor @Test func lineSplitAcrossReads() {
    let h = Harness()
    h.tick()
    let line = Data(snapshot(["mx-a"], built: h.now).utf8) + Data(#"{"type":"alive"}"#.utf8 + [0x0A])
        + Data(snapshot(["mx-b"], built: h.now + 1).utf8)
    let cut = line.count / 3
    h.process.send(line.prefix(cut))
    #expect(h.store.rows.isEmpty)
    h.process.send(line.dropFirst(cut).prefix(cut))
    #expect(h.store.rows.map(\.id) == ["mx-a"])
    h.process.send(line.dropFirst(2 * cut))
    #expect(h.store.rows.map(\.id) == ["mx-b"])
}

@MainActor @Test func unknownVersionOrTypeIsIgnored() {
    let h = Harness()
    h.tick()
    h.process.send(#"{"type":"snapshot","version":2,"built":\#(h.now),"streams":{"rows":"a newer shape"},"manager":{}}"# + "\n")
    h.process.send(#"{"type":"progress","percent":50}"# + "\n" + "not json\n")
    #expect(h.store.rows.isEmpty && h.manager.state == nil && !h.feed.isLive)
    // The process is still heard from, so it is not restarted for silence.
    h.tick(after: 29)
    h.process.send(#"{"type":"progress"}"# + "\n")
    h.tick(after: 29)
    #expect(h.processes.count == 1 && !h.process.stopped)
    h.process.send(snapshot(["mx-a"], built: h.now))
    #expect(h.store.rows.map(\.id) == ["mx-a"] && h.feed.isLive)
}

@MainActor @Test func restartDelaysDoubleToThirtySecondsAndResetAfterASnapshot() {
    let h = Harness()
    h.tick()
    var delays = [Double]()
    for _ in 0..<7 {
        h.process.exit()
        let exited = h.now, count = h.processes.count
        while h.processes.count == count { h.tick(after: 0.5) }
        delays.append(h.now - exited)
    }
    #expect(delays == [1, 2, 4, 8, 16, 30, 30])
    h.process.send(snapshot(["mx-a"], built: h.now))
    h.process.exit()
    #expect(!h.feed.isLive)
    h.tick(after: 0.5)
    #expect(h.processes.count == 8)
    h.tick(after: 0.5)
    #expect(h.processes.count == 9)
    // A late line or exit from a process that was replaced changes nothing.
    h.processes[7].send(snapshot(["mx-old"], built: h.now + 100))
    h.processes[7].exit()
    #expect(h.store.rows.map(\.id) == ["mx-a"])
    h.tick(after: 0.5)
    #expect(h.processes.count == 9)
}

@MainActor @Test func thirtySecondsOfSilenceRestarts() {
    let h = Harness()
    h.tick()
    h.process.send(snapshot(["mx-a"], built: h.now))
    h.tick(after: 10)
    h.process.send(#"{"type":"alive"}"# + "\n")
    h.tick(after: 29)
    #expect(h.processes.count == 1 && h.feed.isLive)
    h.tick(after: 1)
    #expect(h.processes[0].stopped && !h.feed.isLive)
    h.tick(after: 1)
    #expect(h.processes.count == 2)
}

@MainActor @Test func fallbackRefreshRunsWhileDownAndStopsAfter() async {
    let h = Harness()
    h.listed = ["mx-polled"]
    await h.feed.refreshStreams()
    #expect(await h.feed.refreshManager())
    #expect(h.calls == ["list", "manager-state"])
    #expect(h.store.rows.map(\.id) == ["mx-polled"] && h.manager.state?.briefing == "polled")
    h.tick()
    h.now += 1
    h.process.send(snapshot(["mx-a"], built: h.now))
    await h.feed.refreshStreams()
    #expect(await h.feed.refreshManager())
    #expect(await h.feed.refreshManager() == false)
    #expect(h.calls == ["list", "manager-state"])
    #expect(h.store.rows.map(\.id) == ["mx-a"])
    h.process.exit()
    await h.feed.refreshStreams()
    _ = await h.feed.refreshManager()
    #expect(h.calls == ["list", "manager-state", "list", "manager-state"])
    // A list that started before the last snapshot was built does not replace it.
    #expect(h.store.rows.map(\.id) == ["mx-polled"])
    h.listed = ["mx-late"]
    h.holdList = true
    let late = Task { await h.store.refresh() }
    while h.heldList == nil { await Task.yield() }
    h.tick(after: 1)
    h.process.send(snapshot(["mx-b"], built: h.now))
    h.heldList?.resume()
    await late.value
    #expect(h.store.rows.map(\.id) == ["mx-b"])
}

@MainActor @Test func theLastRowsStayWhileTheFeedComesBackAndAnErrorWaitsTenSeconds() async {
    let h = Harness()
    h.listFails = true
    // Nothing to show meanwhile: the owner sees the error at once.
    await h.feed.refreshStreams()
    #expect(!h.store.loadError.isEmpty)
    h.tick()
    h.process.send(snapshot(["mx-a"], built: h.now))
    #expect(h.store.loadError.isEmpty)
    h.process.exit()
    for _ in 0..<3 {
        await h.feed.refreshStreams()
        #expect(h.store.loadError.isEmpty && h.store.rows.map(\.id) == ["mx-a"])
        h.tick(after: 3)
    }
    h.tick(after: 0.9)
    #expect(h.store.loadError.isEmpty)
    h.tick(after: 0.1)
    #expect(!h.store.loadError.isEmpty && h.store.rows.map(\.id) == ["mx-a"])
    h.process.send(snapshot(["mx-b"], built: h.now))
    #expect(h.store.loadError.isEmpty && h.store.rows.map(\.id) == ["mx-b"])
}

@MainActor @Test func aFeedThatNeverGivesRowsIsReplacedByWatchAlone() {
    let h = Harness()
    h.tick()
    h.process.exit()
    h.tick(after: 1)
    #expect(h.alone == [false, true])
    // It gives rows; when it ends, the feed is tried again.
    h.process.send(snapshot(["mx-a"], built: h.now))
    h.process.exit()
    h.tick(after: 1)
    #expect(h.alone == [false, true, false])
    h.process.send(snapshot(["mx-a"], built: h.now))
    h.process.exit()
    h.tick(after: 1)
    #expect(h.alone == [false, true, false, false])
}

@MainActor @Test func whileTheFeedRunsAnActionShowsItsRowsAndNoList() async {
    let h = Harness()
    h.listed = ["mx-listed"]
    h.tick()
    h.process.send(snapshot(["mx-a"], built: h.now))
    h.now += 1
    h.process.onAsk = { [unowned h] in h.process.send(snapshot(["mx-asked"], built: h.now)) }
    #expect(await h.store.perform(["open", "mx-a"]) != nil)
    #expect(h.calls == ["open"] && h.store.rows.map(\.id) == ["mx-asked"])
    // It ends instead of answering: then `list` does.
    h.now += 1
    h.process.onAsk = { [unowned h] in h.process.exit() }
    #expect(await h.store.perform(["open", "mx-a"]) != nil)
    #expect(h.calls == ["open", "open", "list"] && h.store.rows.map(\.id) == ["mx-listed"])
    // It comes up during a `list`, which may have read an older state than it shows.
    h.now += 1
    h.holdList = true
    let refresh = Task { await h.store.refresh() }
    while h.heldList == nil { await Task.yield() }
    h.tick(after: 1)
    h.process.onAsk = { [unowned h] in h.process.send(snapshot(["mx-asked"], built: h.now)) }
    h.process.send(snapshot(["mx-fed"], built: h.now - 1.5))
    h.heldList?.resume()
    await refresh.value
    #expect(h.store.rows.map(\.id) == ["mx-asked"])
}

@Test func onlyANewlineEndsALine() {
    // `meridian feed` writes these as they are, and `watch` escapes them.
    let title = "Größe\u{2028}one\u{2029}two\u{85}three 😀"
    let text = #"{"type":"snapshot","version":1,"built":1,"order":["a"],"streams":[\#(row("a", title: title))],"manager":null}"# + "\n"
    let lines = FeedReader().read(Data(text.utf8))
    guard lines.count == 1, case let .snapshot(rows, _, _) = lines[0] else { Issue.record("not one snapshot"); return }
    #expect(rows.map(\.title) == [title])
}

@MainActor @Test func aStateThatComesWhileANewerListIsShownIsNotLost() async {
    let h = Harness()
    h.tick()
    let line = { (rows: String, built: Double) in
        #"{"type":"snapshot","version":1,"built":\#(built),"order":["a"],"streams":[\#(rows)],"manager":null}"# + "\n"
    }
    h.process.send(line(row("a"), h.now - 2))
    #expect(h.store.apply(h.store.rows, built: h.now))
    // The feed's own line is as old as watch's last build. It does not send the row again, but watch builds it too.
    h.process.send(line(row("a", title: "New"), h.now - 2))
    #expect(h.store.rows.map(\.title) == ["Stream"])
    h.process.send(line("", h.now + 1))
    #expect(h.store.rows.map(\.title) == ["New"])
}

@MainActor @Test func snapshotBuiltBeforeAJustCreatedStreamKeepsItsRow() async {
    let h = Harness()
    h.tick()
    h.process.send(snapshot(["mx-old"], built: h.now))
    let built = h.now
    h.now += 1
    let result = await h.store.start(["create", "", "/repo", "", "codex"])
    #expect(result?.id == "mx-new")
    #expect(h.store.rows.map(\.id) == ["mx-new", "mx-old"])
    // Built before the creation returned, so it cannot know the new row yet.
    h.process.send(snapshot(["mx-old", "mx-other"], built: built + 0.5))
    #expect(h.store.rows.map(\.id) == ["mx-new", "mx-old", "mx-other"])
    h.now += 1
    h.process.send(snapshot(["mx-new", "mx-old", "mx-other"], built: h.now))
    #expect(h.store.rows.map(\.id) == ["mx-new", "mx-old", "mx-other"])
    // Once a newer answer has it, the newest answer decides, as for any other row.
    h.process.send(snapshot(["mx-old"], built: h.now + 1))
    #expect(h.store.rows.map(\.id) == ["mx-old"])
}

@MainActor @Test func aBotIsDueOnlyInAStateBuiltAfterItsLastRun() async {
    let h = Harness()
    h.tick()
    h.process.send(snapshot([], built: h.now, manager: managerState(due: true)))
    let bot = { h.manager.state!.bots[0] }
    #expect(h.manager.due(bot()))
    let before = h.now
    h.now += 1
    h.holdManager = true
    let run = Task { await h.manager.runBot("reviewer") }
    for _ in 0..<10_000 where h.heldManager == nil { await Task.yield() }
    guard h.heldManager != nil else { Issue.record("manager-state was not called"); return }
    #expect(h.calls == ["bot-run", "manager-state"], "a run asks for the state when it ends, also while watch runs")
    // Built during the run, it can still call the bot due, and the refresh after the run fails here.
    h.process.send(snapshot([], built: before + 0.5, manager: managerState(due: true)))
    h.managerFails = true
    h.heldManager?.resume()
    await run.value
    #expect(!h.manager.due(bot()))
    h.process.send(snapshot([], built: h.now + 1, manager: managerState(due: true)))
    #expect(h.manager.due(bot()))
}

@MainActor @Test func aFailedRunThatChangesNothingIsStartedAgainByTheLoop() async {
    let h = Harness()
    h.botsFail = true
    h.managerDue = true  // The failed run changed nothing.
    h.tick()
    h.process.send(snapshot([], built: h.now, manager: managerState(due: true)))
    let bot = { h.manager.state!.bots[0] }
    #expect(await h.feed.refreshManager())
    h.now += 1
    await h.manager.runBot("reviewer")
    #expect(h.manager.failures["reviewer"] != nil)
    // watch sends nothing, since nothing changed; the state the run asked for is newer than the run and still due.
    #expect(await h.feed.refreshManager() && h.manager.due(bot()))
    #expect(h.calls == ["bot-run", "manager-state"])
}

@MainActor @Test func aSnapshotThatComesDuringAFallbackRefreshIsActedOn() async {
    let h = Harness()
    h.tick()
    h.holdManager = true
    let fallback = Task { await h.feed.refreshManager() }
    for _ in 0..<10_000 where h.heldManager == nil { await Task.yield() }
    guard h.heldManager != nil else { Issue.record("manager-state was not called"); return }
    // watch comes up while manager-state runs; its newer state keeps the older answer out.
    h.now += 1
    h.process.send(snapshot([], built: h.now, manager: managerState(due: true, briefing: "fed")))
    h.heldManager?.resume()
    #expect(await fallback.value, "the loop still schedules the bots of the state it shows")
    #expect(h.manager.state?.briefing == "fed" && h.manager.due(h.manager.state!.bots[0]))
}

@MainActor @Test func aSnapshotCarriesOnlyTheRowsThatChanged() {
    let h = Harness()
    h.tick()
    let line = { (order: String, rows: String, built: Double) in
        #"{"type":"snapshot","version":1,"built":\#(built),"order":[\#(order)],"streams":[\#(rows)],"manager":null}"# + "\n"
    }
    h.process.send(line(#""a","b","c""#, [row("a"), row("b"), row("c")].joined(separator: ","), h.now))
    h.process.send(line(#""c","a""#, row("a", title: "Renamed"), h.now + 1))
    #expect(h.store.rows.map(\.id) == ["c", "a"] && h.store.rows.map(\.title) == ["Stream", "Renamed"])
    // A row it never sent: start afresh instead of showing a gap, and let the fallback fill in.
    h.process.send(line(#""c","b""#, "", h.now + 2))
    #expect(!h.feed.isLive && h.processes[0].stopped && h.store.rows.map(\.id) == ["c", "a"])
    h.tick(after: 1)
    #expect(h.processes.count == 2)
    // So is a row this app cannot read.
    h.process.send(line(#""a""#, #"{"id":"a"}"#, h.now))
    #expect(!h.feed.isLive && h.process.stopped)
}

@Test func aTenMegabyteSnapshotInSmallReadsIsReadQuickly() {
    let ids = (0..<400).map { "mx-\($0)" }, padding = String(repeating: "x", count: 27_000)
    let text = #"{"type":"snapshot","version":1,"built":1,"order":[\#(ids.map { "\"\($0)\"" }.joined(separator: ","))],"streams":[\#(ids.map { row($0, title: padding) }.joined(separator: ","))],"manager":null}"# + "\n"
    let data = Data(text.utf8), reader = FeedReader(), size = 8192
    #expect(data.count > 10_000_000)
    var lines = [FeedLine]()
    let time = ContinuousClock().measure {
        for start in stride(from: 0, to: data.count, by: size) {
            lines += reader.read(data.subdata(in: start..<min(start + size, data.count)))
        }
    }
    guard case let .snapshot(rows, _, _)? = lines.first else { Issue.record("no snapshot"); return }
    #expect(lines.count == 1 && rows.count == 400)
    // Scanning everything pending again for each read took minutes.
    #expect(time < .seconds(5), "\(time)")
}
