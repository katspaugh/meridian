import Foundation
import Testing
@testable import Meridian

private struct BridgeFailure: LocalizedError {
    var errorDescription: String? { "The bridge failed." }
}

@MainActor private final class FakeBridge {
    var calls = [[String]]()
    var answer: Result<String, Error> = .success(#"{"status": "small", "before": 1, "after": 1, "reason": ""}"#)
    private var held: CheckedContinuation<Void, Never>?
    var hold = false
    var isHeld: Bool { held != nil }

    func run(_ args: [String]) async throws -> Data {
        calls.append(args)
        if hold { await withCheckedContinuation { held = $0 } }
        return Data(try answer.get().utf8)
    }
    func release() { hold = false; held?.resume(); held = nil }
}

@MainActor private func until(_ condition: () -> Bool) async throws {
    for _ in 0..<1000 {
        if condition() { return }
        try await Task.sleep(for: .milliseconds(5))
    }
    Issue.record("Timed out waiting for maintenance")
}

@MainActor @Test func maintenanceRunsAfterLaunchAndEvery30Minutes() async throws {
    let bridge = FakeBridge(), start = Date()
    let maintenance = BeadsMaintenance(run: bridge.run)
    maintenance.tick(now: start)
    try await until { bridge.calls.count == 1 }
    #expect(bridge.calls == [["beads-maintain"]])
    try await Task.sleep(for: .milliseconds(50))
    maintenance.tick(now: start + 29 * 60)
    try await Task.sleep(for: .milliseconds(50))
    #expect(bridge.calls.count == 1)
    maintenance.tick(now: start + 30 * 60)
    try await until { bridge.calls.count == 2 }
}

@MainActor @Test func maintenanceNeverRunsTwiceAtATime() async throws {
    let bridge = FakeBridge(), start = Date()
    let maintenance = BeadsMaintenance(run: bridge.run)
    bridge.hold = true
    maintenance.tick(now: start)  // Returns at once, so the refresh loop never waits for it.
    try await until { bridge.isHeld }
    maintenance.tick(now: start + 3600)
    try await Task.sleep(for: .milliseconds(50))
    #expect(bridge.calls.count == 1)
    bridge.release()
    try await Task.sleep(for: .milliseconds(50))
    maintenance.tick(now: start + 3600)
    try await until { bridge.calls.count == 2 }
}

@MainActor @Test func maintenanceShowsWhyItFailedUntilItSucceeds() async throws {
    let bridge = FakeBridge(), start = Date()
    let maintenance = BeadsMaintenance(run: bridge.run)
    bridge.answer = .success(#"{"status": "failed", "before": 1, "after": 1, "reason": "1 missing: mx-a"}"#)
    maintenance.tick(now: start)
    try await until { maintenance.error == "1 missing: mx-a" }
    bridge.answer = .success(#"{"status": "waiting", "before": 1, "after": 1, "reason": "A terminal is working."}"#)
    maintenance.tick(now: start + 1800)
    try await until { maintenance.error.isEmpty }
    bridge.answer = .failure(BridgeFailure())
    maintenance.tick(now: start + 3600)
    try await until { maintenance.error == "The bridge failed." }
}
