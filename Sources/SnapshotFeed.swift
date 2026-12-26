import Foundation

/// A child process that writes `watch`'s lines until it exits. The feed's only view of it.
@MainActor protocol FeedProcess: AnyObject {
    /// Each read, with the lines it completed, and the exit reach the main queue in the order they happened.
    func start(onLines: @escaping @MainActor ([FeedLine]) -> Void, onExit: @escaping @MainActor () -> Void) throws
    /// Ask for a snapshot built from now on, also when nothing changed.
    func ask()
    func stop()
}

/// What one line of `watch` means to the app.
enum FeedLine {
    case snapshot([Stream], ManagerState?, built: Double)
    case error(source: String, message: String)
    /// A snapshot this app cannot read. Later ones build on it, so the feed starts watch afresh.
    case unreadable
    /// An "alive" line, or one from a newer watch: heard from, and nothing more.
    case other
}

/// Turns the bytes of one `watch` process into lines. A first snapshot is several megabytes and arrives in hundreds
/// of reads, so this runs off the main thread and looks at each byte once.
final class FeedReader {
    private var pending = Data()
    /// Every row the process has sent, by ID: a snapshot carries only the rows that changed.
    private var known = [String: Stream]()

    func read(_ data: Data) -> [FeedLine] {
        var lines = [FeedLine](), rest = data[...]
        while let end = rest.firstIndex(of: 0x0A) {
            pending.append(rest[..<end])
            lines.append(line(pending))
            pending = Data()
            rest = rest[rest.index(after: end)...]
        }
        pending.append(rest)
        return lines
    }

    private struct Header: Decodable { let type: String; let version: Int?; let source, message: String? }
    private struct Snapshot: Decodable {
        let built: Double
        let order: [String]
        let streams: [Stream]
        let manager: ManagerState?

        init(from decoder: Decoder) throws {
            let container = try decoder.container(keyedBy: CodingKeys.self)
            built = try container.decode(Double.self, forKey: .built)
            order = try container.decode([String].self, forKey: .order)
            streams = try container.decode([Stream].self, forKey: .streams)
            // A Manager state this app cannot read leaves the last one, like a failed manager-state call.
            manager = (try? container.decodeIfPresent(ManagerState.self, forKey: .manager)) ?? nil
        }
        private enum CodingKeys: String, CodingKey { case built, order, streams, manager }
    }

    private func line(_ data: Data) -> FeedLine {
        guard let header = try? JSONDecoder().decode(Header.self, from: data) else { return .other }
        switch header.type {
        case "error":
            return .error(source: header.source ?? "", message: header.message ?? "")
        case "snapshot" where header.version == SnapshotFeed.version:
            guard let snapshot = try? JSONDecoder().decode(Snapshot.self, from: data) else { return .unreadable }
            for row in snapshot.streams { known[row.id] = row }
            let rows = snapshot.order.compactMap { known[$0] }
            guard rows.count == snapshot.order.count else { return .unreadable }
            if known.count > rows.count { known = Dictionary(rows.map { ($0.id, $0) }) { $1 } }
            return .snapshot(rows, snapshot.manager, built: snapshot.built)
        default:
            return .other
        }
    }
}

/// `meridian feed`, which runs `streams.py watch` and puts what the activity tables say into its rows at once. Without that
/// program, or `alone`, `streams.py watch` by itself: its lines are the same and only later. Both have the environment
/// every bridge call gets. When the app quits or crashes, the pipe to their stdin closes, and they exit.
@MainActor final class WatchProcess: FeedProcess {
    private let process = Process()
    private let alone: Bool

    init(alone: Bool = false) { self.alone = alone }

    private let input = Pipe(), output = Pipe()

    func start(onLines: @escaping @MainActor ([FeedLine]) -> Void, onExit: @escaping @MainActor () -> Void) throws {
        guard let script = Bundle.main.url(forResource: "streams", withExtension: "py") else {
            throw CocoaError(.fileNoSuchFile)
        }
        // Other children, such as a terminal's shell, must not inherit these: one holding the write end would keep
        // watch running after the app is gone.
        for handle in [input.fileHandleForReading, input.fileHandleForWriting,
                       output.fileHandleForReading, output.fileHandleForWriting] {
            _ = fcntl(handle.fileDescriptor, F_SETFD, FD_CLOEXEC)
        }
        // An answer to nobody must not end the app.
        _ = fcntl(input.fileHandleForWriting.fileDescriptor, F_SETNOSIGPIPE, 1)
        let feed = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/meridian")
        if !alone, FileManager.default.isExecutableFile(atPath: feed.path) {
            process.executableURL = feed
            process.arguments = ["feed", script.path]
        } else {
            process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
            process.arguments = [script.path, "watch"]
        }
        process.environment = Bridge.environment(ProcessInfo.processInfo.environment, traced: false)
        process.standardInput = input
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        // The handlers run on their own queues; the main queue keeps chunks and the exit in order.
        let reader = FeedReader()
        output.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            guard !data.isEmpty else { return }
            let lines = reader.read(data)
            DispatchQueue.main.async {
                MainActor.assumeIsolated { onLines(lines) }
            }
        }
        process.terminationHandler = { [output] _ in
            output.fileHandleForReading.readabilityHandler = nil
            DispatchQueue.main.async {
                MainActor.assumeIsolated { onExit() }
            }
        }
        try process.run()
    }

    func ask() { try? input.fileHandleForWriting.write(contentsOf: Data("\n".utf8)) }

    func stop() {
        try? input.fileHandleForWriting.close()
        if process.isRunning { process.terminate() }
    }
}

/// Owns the feed's process and applies what it sends to `Store` and `ManagerStore`.
///
/// It restarts the process after an exit or `silence` seconds without a line, waiting 1, 2, 4… up to 30 s between
/// attempts, and back to 1 s after a snapshot. While no snapshot has come from the running process, `refreshStreams`
/// and `refreshManager` start `list` and `manager-state` as the refresh loop always did. While it runs, the rows come from
/// it alone: `list` reads the tables once and answers later, so it could bring back a state that the feed has replaced.
@MainActor final class SnapshotFeed {
    static let silence: TimeInterval = 30
    static let longestDelay: TimeInterval = 30
    nonisolated static let version = 1

    private let store: Store
    private let manager: ManagerStore
    /// `alone`: `streams.py watch` without the program that runs it.
    private let makeProcess: @MainActor (_ alone: Bool) -> FeedProcess
    private let clock: () -> Date
    private var process: FeedProcess?
    /// Which process the events come from; an older one's late lines and exit are ignored.
    private var generation = 0
    private var lastHeard = Date.distantPast
    private var nextStart = Date.distantPast
    private var delay: TimeInterval = 1
    private var ticking: Task<Void, Never>?
    private var stopped = false
    /// One that ended without a snapshot is followed by the other kind.
    private var alone = false, hadRows = false
    /// A snapshot came from the running process, and it has been heard from since.
    private(set) var isLive = false

    init(store: Store, manager: ManagerStore, clock: @escaping () -> Date = Date.init,
         makeProcess: @escaping @MainActor (_ alone: Bool) -> FeedProcess = { WatchProcess(alone: $0) }) {
        self.store = store
        self.manager = manager
        self.clock = clock
        self.makeProcess = makeProcess
        store.askFeed = { [weak self] in await self?.ask() }
    }

    /// Starts watch now and looks after it once a second. Call after setup passed.
    func start() {
        stopped = false
        tick()
        ticking = ticking ?? Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                self?.tick()
            }
        }
    }

    /// Ends watch for good, as the app quits.
    func stop() {
        stopped = true
        ticking?.cancel()
        ticking = nil
        end()
    }

    func tick(now: Date? = nil) {
        let now = now ?? clock()
        guard !stopped else { return }
        store.showOldError()
        if process != nil, now.timeIntervalSince(lastHeard) >= Self.silence {
            end()
            failed(at: now)
        }
        guard process == nil, now >= nextStart else { return }
        generation += 1
        let current = generation, started = makeProcess(alone)
        lastHeard = now
        hadRows = false
        process = started
        do {
            try started.start(onLines: { [weak self] in self?.receive($0, from: current) },
                              onExit: { [weak self] in self?.exited(current) })
        } catch {
            process = nil
            failed(at: now)
        }
    }

    /// Has the process build the rows from now on, and waits until they are shown. False when they did not come, and nil
    /// when no process is there to ask.
    private func ask() async -> Bool? {
        guard isLive, let process else { return nil }
        let asked = clock().timeIntervalSince1970, source = generation, end = ContinuousClock.now + .seconds(10)
        process.ask()
        while isLive, source == generation, ContinuousClock.now < end {
            if store.rowsBuilt >= asked { return true }
            do { try await Task.sleep(for: .milliseconds(20)) } catch { return false }
        }
        return false
    }

    /// The loop's sidebar refresh: `list` only while watch is down.
    func refreshStreams() async {
        if !isLive { await store.refresh() }
    }

    /// The loop's Manager refresh: `manager-state` only while watch is down. Returns whether a state came that the
    /// loop has not acted on yet.
    func refreshManager() async -> Bool {
        if !isLive { await manager.refresh() }
        // A snapshot that came during the refresh counts as well, even when it kept the refresh's answer out.
        return manager.takeNewState()
    }

    func receive(_ lines: [FeedLine], from source: Int) {
        guard source == generation, process != nil else { return }
        lastHeard = clock()
        for line in lines {
            switch line {
            case let .snapshot(rows, state, built):
                store.apply(rows, built: built)
                if let state { manager.apply(state, built: built) }
                isLive = true
                hadRows = true
                delay = 1
            case let .error(source, message):
                if source == "manager" { manager.showError(message) } else { store.showError(message) }
            case .unreadable:
                // The fallback refresh takes over, and shows its own error if it cannot read the rows either.
                end()
                failed(at: clock())
                return
            case .other:
                break
            }
        }
    }

    private func exited(_ source: Int) {
        guard source == generation, process != nil else { return }
        process = nil
        failed(at: clock())
    }

    private func end() {
        process?.stop()
        process = nil
        generation += 1
    }

    private func failed(at now: Date) {
        isLive = false
        alone = !hadRows && !alone
        nextStart = now + delay
        delay = min(delay * 2, Self.longestDelay)
    }
}
