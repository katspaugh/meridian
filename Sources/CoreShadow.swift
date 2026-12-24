import Foundation

/// Keeps the core's shadow running: `meridian serve --shadow`, which decides every terminal's state itself and compares
/// it with the bridge's. Nothing uses its answers yet, so when it is missing or ends, only its line in Settings says so.
@MainActor final class CoreShadow {
    /// Two starts are at least this far apart, in seconds.
    static let interval: TimeInterval = 60

    private let run: @MainActor () async -> Void
    private let clock: () -> Date
    private let sleep: (TimeInterval) async throws -> Void
    private var running: Task<Void, Never>?

    /// `run` starts the process and returns when it has ended. Cancelling it ends the process.
    init(run: @escaping @MainActor () async -> Void = CoreShadow.serve, clock: @escaping () -> Date = Date.init,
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

    /// Ends it for good, as the app quits.
    func stop() {
        running?.cancel()
    }

    private static func serve() async {
        let process = Process(), input = Pipe()
        process.executableURL = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers/meridian")
        process.arguments = ["serve", "--shadow"]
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
