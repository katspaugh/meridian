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
    #"{"type":"snapshot","version":\#(version),"built":\#(built),"streams":[\#(ids.map { row($0) }.joined(separator: ","))],"manager":\#(manager ?? "null")}"# + "\n"
}

@MainActor private final class FakeProcess: FeedProcess {
    var onData: (@MainActor (Data) -> Void)?
    var onExit: (@MainActor () -> Void)?
    var stopped = false
    func start(onData: @escaping @MainActor (Data) -> Void, onExit: @escaping @MainActor () -> Void) throws {
        self.onData = onData
        self.onExit = onExit
    }
    func stop() { stopped = true }
    func send(_ text: String) { onData?(Data(text.utf8)) }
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
    lazy var store = Store(run: { [unowned self] args, _ in
        calls.append(args[0])
        if args[0] == "start" { return Data(#"{"id":"mx-new","stream":\#(row("mx-new"))}"#.utf8) }
        if holdList { await withCheckedContinuation { heldList = $0 } }
        return Data("[\(listed.map { row($0) }.joined(separator: ","))]".utf8)
    }, clock: { [unowned self] in now })
    lazy var manager = ManagerStore(run: { [unowned self] args in
        calls.append(args[0])
        if args[0] == "bot-run", botsFail { throw SetupError.toolsMissing }
        if args[0] == "manager-state", holdManager { await withCheckedContinuation { heldManager = $0 } }
        return Data((args[0] == "manager-state" ? managerState(briefing: "polled") : "{}").utf8)
    }, clock: { [unowned self] in now })
    lazy var feed = SnapshotFeed(store: store, manager: manager, clock: { [unowned self] in Date(timeIntervalSince1970: now) },
                                 makeProcess: { [unowned self] in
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
    // An error from watch shows like a failed list, and the next snapshot clears it.
    h.process.send(#"{"type":"error","source":"streams","message":"Dolt is busy"}"# + "\n")
    h.process.send(#"{"type":"error","source":"manager","message":"bad bot"}"# + "\n")
    #expect(h.store.loadError == "Dolt is busy" && h.manager.loadError == "bad bot")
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
    h.process.onData?(line.prefix(cut))
    #expect(h.store.rows.isEmpty)
    h.process.onData?(line.dropFirst(cut).prefix(cut))
    #expect(h.store.rows.map(\.id) == ["mx-a"])
    h.process.onData?(line.dropFirst(2 * cut))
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
    await h.manager.runBot("reviewer")
    #expect(h.calls == ["bot-run"], "a scheduled run waits for watch's next state")
    // Built before the run ended, it can still call the bot due: never start it again on that.
    h.process.send(snapshot([], built: before + 0.5, manager: managerState(due: true)))
    #expect(!h.manager.due(bot()))
    h.process.send(snapshot([], built: h.now + 1, manager: managerState(due: true)))
    #expect(h.manager.due(bot()))
    await h.manager.runBot("reviewer", manual: true)
    #expect(h.calls == ["bot-run", "bot-run", "manager-state"], "the owner's click still refreshes at once")
}

@MainActor @Test func aFailedRunIsRetriedOnceWatchFindsTheStateUnchanged() async {
    let h = Harness()
    h.botsFail = true
    h.tick()
    h.process.send(snapshot([], built: h.now, manager: managerState(due: true)))
    let bot = { h.manager.state!.bots[0] }
    #expect(await h.feed.refreshManager())
    h.now += 1
    await h.manager.runBot("reviewer")
    #expect(h.manager.failures["reviewer"] != nil && !h.manager.due(bot()))
    // The failed run changed nothing, so watch sends no snapshot, only when it built the same state again.
    h.process.send(#"{"type":"alive","built":\#(h.now - 0.5)}"# + "\n")
    #expect(await h.feed.refreshManager() && !h.manager.due(bot()), "built before the run ended")
    h.process.send(#"{"type":"alive","built":\#(h.now + 10)}"# + "\n")
    #expect(await h.feed.refreshManager() && h.manager.due(bot()))
    #expect(h.calls == ["bot-run"])
    // A plain alive line, or one after the Manager state went missing, confirms nothing.
    h.now += 20
    await h.manager.runBot("reviewer")
    h.process.send(#"{"type":"alive"}"# + "\n")
    #expect(await h.feed.refreshManager() == false)
    h.process.send(snapshot([], built: h.now - 1, manager: nil))
    h.process.send(#"{"type":"alive","built":\#(h.now + 10)}"# + "\n")
    #expect(!h.manager.due(bot()))
}

@MainActor @Test func aSnapshotThatComesDuringAFallbackRefreshIsActedOn() async {
    let h = Harness()
    h.tick()
    h.holdManager = true
    let fallback = Task { await h.feed.refreshManager() }
    while h.heldManager == nil { await Task.yield() }
    // watch comes up while manager-state runs; its newer state keeps the older answer out.
    h.now += 1
    h.process.send(snapshot([], built: h.now, manager: managerState(due: true, briefing: "fed")))
    h.heldManager?.resume()
    #expect(await fallback.value, "the loop still schedules the bots of the state it shows")
    #expect(h.manager.state?.briefing == "fed" && h.manager.due(h.manager.state!.bots[0]))
}
