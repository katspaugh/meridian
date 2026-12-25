import AppKit
import Foundation
import SwiftUI
import Testing
@testable import Meridian

private let sources = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
    .deletingLastPathComponent().appendingPathComponent("Sources")

/// Runs the real bridge on a temporary data directory. The bridge accepts owner saves only from the app's own
/// executable, which a test is not, so that one check is answered here.
private func bridge(_ home: URL, _ args: [String], _ input: Data) throws -> Data {
    let process = Process(), output = Pipe(), stdin = Pipe()
    process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    process.arguments = ["-c", """
        import sys; sys.path.insert(0, sys.argv.pop(1)); import streams
        streams.called_by_app = lambda: True
        if sys.argv[1] == "seed":
            with streams.database() as db:
                streams.manager_store.set_setting(db, "project:mx-a", "/example/acme")
                db.execute('''INSERT INTO retro_proposals (kind,project,text,rationale,evidence,base,created,triggers)
                    VALUES ('project_rule','/example/acme','Rebuild the app after changing the bridge.',
                    'Two handoffs shipped a stale bundle.','[]',?,1,'{"paths":["Sources/*.py"],"commands":[],"phase":"tool"}')''',
                    (streams.manager_store.rules_text(streams.ROOT, "/example/acme"),))
        else:
            streams.main(*sys.argv[1:])
        """, sources.path] + args
    process.environment = ["MERIDIAN_HOME": home.path, "PATH": "/usr/bin:/bin", "HOME": home.path, "PYTHONDONTWRITEBYTECODE": "1"]
    process.standardOutput = output
    process.standardInput = stdin
    try process.run()
    stdin.fileHandleForWriting.write(input)
    try stdin.fileHandleForWriting.close()
    let data = output.fileHandleForReading.readDataToEndOfFile()
    process.waitUntilExit()
    guard process.terminationStatus == 0 else { throw CocoaError(.executableLoad) }
    return data
}

/// The bridge reads rules with the core's program, as built from this checkout.
private func buildCore() throws {
    let build = Process()
    build.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    build.arguments = ["-c", "import sys; sys.path.insert(0, sys.argv[1]); import core_binary; core_binary.build()",
                       sources.deletingLastPathComponent().appendingPathComponent("Tests").path]
    try build.run()
    build.waitUntilExit()
    try #require(build.terminationStatus == 0)
}

/// Draws the panel offscreen. MERIDIAN_RENDER_DIR=folder keeps the pictures.
@MainActor private func render(_ store: WorkflowStore, _ name: String) throws {
    guard let folder = ProcessInfo.processInfo.environment["MERIDIAN_RENDER_DIR"] else { return }
    let panel = WorkflowPanel(node: .standingRules, store: store, manager: ManagerStore(), streams: [], actions: WorkflowActions(),
                              select: { _ in })
    let window = NSWindow(contentRect: NSRect(x: -10000, y: -10000, width: 340, height: 780), styleMask: [.titled],
                          backing: .buffered, defer: false)
    window.isReleasedWhenClosed = false
    window.appearance = NSAppearance(named: .aqua)
    let host = NSHostingView(rootView: panel.frame(width: 340, height: 780))
    window.contentView = host
    window.orderFront(nil)
    defer { window.close() }
    RunLoop.main.run(until: Date().addingTimeInterval(0.5))
    let bitmap = try #require(host.bitmapImageRepForCachingDisplay(in: host.bounds))
    host.cacheDisplay(in: host.bounds, to: bitmap)
    try #require(bitmap.representation(using: .png, properties: [:]))
        .write(to: URL(fileURLWithPath: folder).appendingPathComponent(name + ".png"))
}

/// The panel's own store and drafts against the real Python bridge: load, edit a rule's scope, save a proposal.
@MainActor @Test func scopesRoundTripThroughTheRealBridge() async throws {
    try buildCore()
    let home = FileManager.default.temporaryDirectory.appendingPathComponent("scoped-rules-" + UUID().uuidString)
    try FileManager.default.createDirectory(at: home, withIntermediateDirectories: true)
    defer { try? FileManager.default.removeItem(at: home) }
    let project = "/example/acme"
    let store = WorkflowStore(bridge: { args, input in try bridge(home, args, input) })
    try await store.saveRules(project, rules: ["Run the tests.", "Check both appearances."], previous: [])
    _ = try bridge(home, ["seed"], Data())
    try await store.refreshRules()
    await store.refreshRetro()
    let proposal = try #require(store.retro?.pending.first)
    #expect(proposal.triggers == RuleScope(paths: ["Sources/*.py"], phase: .tool))
    #expect(store.rules.first?.rules == ["Run the tests.", "Check both appearances."])

    // What the pencil, the menu and the fields change.
    let rules = try #require(store.rules.first?.rules)
    store.drafts.rules[project, default: RuleDraft()].edit.beginEdit(1, rules: rules)
    store.drafts.rules[project]?.text = rules[1].text
    store.drafts.rules[project]?.scope = ScopeDraft(RuleScope(paths: ["Sources/*.swift"], commands: [#"build\.sh|git push"#], phase: .tool))
    try render(store, "editing")
    let draft = try #require(store.drafts.rules[project])
    let change = try #require(draft.edit.edited(draft.text, scope: draft.scope.scope))
    try await store.saveRules(project, rules: change.rules, previous: change.previous)
    store.drafts.rules[project] = nil
    let scoped = StandingRule(text: "Check both appearances.",
                              scope: RuleScope(paths: ["Sources/*.swift"], commands: [#"build\.sh|git push"#], phase: .tool))
    #expect(store.rules.first?.rules == ["Run the tests.", scoped])

    // The rules changed since Retro's proposal, so the bridge refuses it and the changed scope stays on the card.
    store.drafts.proposals[proposal.id] = ScopeDraft(RuleScope(phase: .handoff))
    await #expect(throws: (any Error).self) { try await store.decide(proposal, apply: true, scope: RuleScope(phase: .handoff)) }
    #expect(store.drafts.proposals[proposal.id]?.phase == .handoff)
    try render(store, "saved")
    _ = try bridge(home, ["seed"], Data())
    await store.refreshRetro()
    let current = try #require(store.retro?.pending.last)
    try await store.decide(current, apply: true, scope: RuleScope(phase: .handoff))
    #expect(store.rules.first?.rules == ["Run the tests.", scoped,
        StandingRule(text: "Rebuild the app after changing the bridge.", scope: RuleScope(phase: .handoff))])
}
