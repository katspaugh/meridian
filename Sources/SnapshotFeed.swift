import Foundation

/// A child process that writes newline-separated data until it exits. The feed's only view of `watch`.
@MainActor protocol FeedProcess: AnyObject {
    /// Each chunk and the exit reach the main queue in the order they happened.
    func start(onData: @escaping @MainActor (Data) -> Void, onExit: @escaping @MainActor () -> Void) throws
    func stop()
}

/// `streams.py watch`, with the environment every bridge call gets. Its stdin is a pipe the app never writes to:
/// when the app quits or crashes the pipe closes, and watch exits.
@MainActor final class WatchProcess: FeedProcess {
    private let process = Process()
    private let input = Pipe(), output = Pipe()

    func start(onData: @escaping @MainActor (Data) -> Void, onExit: @escaping @MainActor () -> Void) throws {
        guard let script = Bundle.main.url(forResource: "streams", withExtension: "py") else {
            throw CocoaError(.fileNoSuchFile)
        }
        // Other children, such as a terminal's shell, must not inherit these: one holding the write end would keep
        // watch running after the app is gone.
        for handle in [input.fileHandleForReading, input.fileHandleForWriting,
                       output.fileHandleForReading, output.fileHandleForWriting] {
            _ = fcntl(handle.fileDescriptor, F_SETFD, FD_CLOEXEC)
        }
        process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        process.arguments = [script.path, "watch"]
        process.environment = Bridge.environment(ProcessInfo.processInfo.environment, traced: false)
        process.standardInput = input
        process.standardOutput = output
        process.standardError = FileHandle.nullDevice
        // The handlers run on their own queues; the main queue keeps chunks and the exit in order.
        output.fileHandleForReading.readabilityHandler = { handle in
            let data = handle.availableData
            DispatchQueue.main.async {
                MainActor.assumeIsolated { if !data.isEmpty { onData(data) } }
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

    func stop() {
        try? input.fileHandleForWriting.close()
        if process.isRunning { process.terminate() }
    }
}

/// Owns the `watch` process and applies what it sends to `Store` and `ManagerStore`.
///
/// It restarts watch after an exit or `silence` seconds without a line, waiting 1, 2, 4… up to 30 s between
/// attempts, and back to 1 s after a snapshot. While no snapshot has come from the running process, `refreshStreams`
/// and `refreshManager` start `list` and `manager-state` as the refresh loop always did.
@MainActor final class SnapshotFeed {
    static let silence: TimeInterval = 30
    static let longestDelay: TimeInterval = 30
    nonisolated static let version = 1

    private let store: Store
    private let manager: ManagerStore
    private let makeProcess: @MainActor () -> FeedProcess
    private let clock: () -> Date
    private var process: FeedProcess?
    /// Which process the events come from; an older one's late lines and exit are ignored.
    private var generation = 0
    private var pending = Data()
    private var lastHeard = Date.distantPast
    private var nextStart = Date.distantPast
    private var delay: TimeInterval = 1
    private var ticking: Task<Void, Never>?
    private var stopped = false
    /// A snapshot came from the running process, and it has been heard from since.
    private(set) var isLive = false

    init(store: Store, manager: ManagerStore, clock: @escaping () -> Date = Date.init,
         makeProcess: @escaping @MainActor () -> FeedProcess = { WatchProcess() }) {
        self.store = store
        self.manager = manager
        self.clock = clock
        self.makeProcess = makeProcess
        manager.followsFeed = { [weak self] in self?.isLive == true }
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
        if process != nil, now.timeIntervalSince(lastHeard) >= Self.silence {
            end()
            failed(at: now)
        }
        guard process == nil, now >= nextStart else { return }
        generation += 1
        let current = generation, started = makeProcess()
        pending = Data()
        lastHeard = now
        process = started
        do {
            try started.start(onData: { [weak self] in self?.receive($0, from: current) },
                              onExit: { [weak self] in self?.exited(current) })
        } catch {
            process = nil
            failed(at: now)
        }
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

    func receive(_ data: Data, from source: Int) {
        guard source == generation, process != nil else { return }
        lastHeard = clock()
        pending.append(data)
        while let end = pending.firstIndex(of: 0x0A) {
            let line = pending[pending.startIndex..<end]
            pending = Data(pending[pending.index(after: end)...])
            handle(Data(line))
        }
    }

    private struct Line: Decodable {
        let type: String
        let version: Int?
        let built: Double?
        let streams: [Stream]?
        let manager: ManagerState?
        let source, message: String?

        init(from decoder: Decoder) throws {
            let container = try decoder.container(keyedBy: CodingKeys.self)
            type = try container.decode(String.self, forKey: .type)
            version = try container.decodeIfPresent(Int.self, forKey: .version)
            built = try container.decodeIfPresent(Double.self, forKey: .built)
            source = try container.decodeIfPresent(String.self, forKey: .source)
            message = try container.decodeIfPresent(String.self, forKey: .message)
            // A snapshot of another version may have rows this app cannot read; it is ignored, not an error.
            streams = version == SnapshotFeed.version ? try container.decodeIfPresent([Stream].self, forKey: .streams) : nil
            // A Manager state this app cannot read leaves the last one, like a failed manager-state call.
            manager = version == SnapshotFeed.version ? (try? container.decodeIfPresent(ManagerState.self, forKey: .manager)) ?? nil : nil
        }
        private enum CodingKeys: String, CodingKey { case type, version, built, streams, manager, source, message }
    }

    private func handle(_ data: Data) {
        guard let line = try? JSONDecoder().decode(Line.self, from: data) else { return }
        switch line.type {
        case "snapshot":
            guard line.version == Self.version, let rows = line.streams, let built = line.built else { return }
            store.apply(rows, built: built)
            if let state = line.manager { manager.apply(state, built: built, fromFeed: true) } else { manager.feedStateMissing() }
            isLive = true
            delay = 1
        case "alive":
            // After a build that found nothing new, watch says when it was built.
            if isLive, let built = line.built { manager.confirm(built: built) }
        case "error":
            if line.source == "manager" {
                manager.showError(line.message ?? "")
            } else {
                store.showError(line.message ?? "")
            }
        default:
            break  // A line from a newer watch.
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
        nextStart = now + delay
        delay = min(delay * 2, Self.longestDelay)
    }
}
