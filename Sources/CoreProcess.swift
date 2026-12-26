import Foundation

/// Keeps the core running: `meridian serve`, the one writer of what every agent terminal is doing. Its first start takes
/// those tables over from the bridge, unless the file `activity-owner` in the data folder says `python`: then it gives
/// them back and ends. While it is missing, agents' hooks answer themselves or leave their events for its next start.
@MainActor final class CoreProcess {
    /// Two starts are at least this far apart, in seconds.
    static let interval: TimeInterval = 60

    private let run: @MainActor () async -> Void
    private let clock: () -> Date
    private let sleep: (TimeInterval) async throws -> Void
    private var running: Task<Void, Never>?

    /// `run` starts the process and returns when it has ended. Cancelling it ends the process.
    init(run: @escaping @MainActor () async -> Void = CoreProcess.serve, clock: @escaping () -> Date = Date.init,
         sleep: @escaping (TimeInterval) async throws -> Void = { try await Task.sleep(for: .seconds($0)) }) {
        self.run = run
        self.clock = clock
        self.sleep = sleep
    }

    func start() {
        running = running ?? Task { [run, clock, sleep] in
            while !Task.isCancelled {
                let started = clock()
                await run()
                try? await sleep(max(0, Self.interval - clock().timeIntervalSince(started)))
            }
        }
    }

    /// Ends it, whatever it is doing, and starts the next one at once: for a switch of the owner, which a start makes.
    /// The next one waits until this one has let go of the tables.
    func restart() {
        stop()
        running = nil
        start()
    }

    /// Ends it for good, as the app quits.
    func stop() {
        running?.cancel()
    }

    private static func serve() async {
        let process = Process(), input = Pipe()
        process.executableURL = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/meridian")
        process.arguments = ["serve"]
        process.environment = Bridge.environment(ProcessInfo.processInfo.environment, traced: false)
        process.qualityOfService = .utility
        // It ends when this pipe closes, also after a crash of the app. No other child may hold the pipe open.
        for handle in [input.fileHandleForReading, input.fileHandleForWriting] {
            _ = fcntl(handle.fileDescriptor, F_SETFD, FD_CLOEXEC)
        }
        process.standardInput = input
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        await withTaskCancellationHandler {
            await withCheckedContinuation { ended in
                process.terminationHandler = { _ in ended.resume() }
                do { try process.run() } catch {
                    process.terminationHandler = nil
                    ended.resume()
                }
            }
        } onCancel: {
            if process.isRunning { process.terminate() }
        }
        try? input.fileHandleForWriting.close()
    }
}
