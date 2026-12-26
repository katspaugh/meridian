import Foundation
import Testing
@testable import Meridian

/// A core over made-up processes and a clock that only `sleep` and the test move. The core's loop may outlive the test, so it
/// holds this.
@MainActor private final class Runs {
    var now = 1_000_000.0
    var starts = [Double]()
    /// How long each process lives; after the last one, the next runs until it is stopped.
    var lives: [Double]
    var stopped = false
    init(_ lives: [Double]) { self.lives = lives }

    lazy var core = CoreProcess(run: { [self] in
        starts.append(now)
        guard !lives.isEmpty else {
            try? await Task.sleep(for: .seconds(600))
            stopped = Task.isCancelled
            return
        }
        now += lives.removeFirst()
    }, clock: { [self] in Date(timeIntervalSince1970: now) }, sleep: { [self] seconds in
        await MainActor.run { now += seconds }
    })

    func wait(until done: () -> Bool) async {
        for _ in 0..<2000 where !done() { try? await Task.sleep(for: .milliseconds(5)) }
    }
}

@MainActor @Test func theCoreStartsAgainAtMostOnceAMinute() async {
    // Missing, ended after ten seconds, and ended after an hour.
    let runs = Runs([0, 10, 3600])
    runs.core.start()
    runs.core.start()
    await runs.wait { runs.starts.count == 4 }
    #expect(runs.starts == [0, 60, 120, 3720].map { 1_000_000 + $0 })
    runs.core.stop()
    await runs.wait { runs.stopped }
    #expect(runs.stopped)
    #expect(runs.starts.count == 4)
}

@MainActor @Test func aCoreThatIsStartedAgainWaitsForNothing() async {
    // The first process runs until it is stopped; the owner then asks for a switch.
    let runs = Runs([])
    runs.core.start()
    await runs.wait { runs.starts.count == 1 }
    runs.core.restart()
    await runs.wait { runs.stopped && runs.starts.count == 2 }
    #expect(runs.stopped)
    #expect(runs.starts == [1_000_000, 1_000_000])
    // One that has just ended is started at once too.
    let ended = Runs([1])
    ended.core.restart()
    await ended.wait { ended.starts.count == 2 }
    #expect(ended.starts == [1_000_000, 1_000_060])
}
