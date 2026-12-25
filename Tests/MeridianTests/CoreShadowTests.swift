import Foundation
import Testing
@testable import Meridian

/// A shadow over made-up processes and a clock that only `sleep` and the test move.
@MainActor private final class Runs {
    var now = 1_000_000.0
    var starts = [Double]()
    /// How long each process lives; after the last one, the next runs until it is stopped.
    var lives: [Double]
    var stopped = false
    init(_ lives: [Double]) { self.lives = lives }

    /// Holds these runs until its task ends: after `stop` the task still asks for the time and sleeps once, which can be
    /// after the test has returned.
    func shadow() -> CoreShadow { CoreShadow(run: { [self] in
        starts.append(now)
        guard !lives.isEmpty else {
            try? await Task.sleep(for: .seconds(600))
            stopped = Task.isCancelled
            return
        }
        now += lives.removeFirst()
    }, clock: { [self] in Date(timeIntervalSince1970: now) }, sleep: { [self] seconds in
        await MainActor.run { now += seconds }
    }) }

    func wait(until done: () -> Bool) async {
        for _ in 0..<2000 where !done() { try? await Task.sleep(for: .milliseconds(5)) }
    }
}

@MainActor @Test func theShadowStartsAgainAtMostOnceAMinute() async {
    // Missing, ended after ten seconds, and ended after an hour.
    let runs = Runs([0, 10, 3600]), shadow = runs.shadow()
    shadow.start()
    shadow.start()
    await runs.wait { runs.starts.count == 4 }
    #expect(runs.starts == [0, 60, 120, 3720].map { 1_000_000 + $0 })
    shadow.stop()
    await runs.wait { runs.stopped }
    #expect(runs.stopped)
    #expect(runs.starts.count == 4)
}
