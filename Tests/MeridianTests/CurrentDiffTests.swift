import Foundation
import Testing
@testable import Meridian

private let sources = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
    .deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("Sources")

private struct Failure: LocalizedError {
    let errorDescription: String?
}

/// Runs a command and returns its output, failing like `Bridge.run` with the command's stderr.
private func execute(_ executable: String, _ arguments: [String], home: URL? = nil, in folder: URL? = nil) throws -> Data {
    let process = Process(), output = Pipe(), errors = Pipe()
    process.executableURL = URL(fileURLWithPath: executable)
    process.arguments = arguments
    if let folder { process.currentDirectoryURL = folder }
    if let home {
        process.environment = ProcessInfo.processInfo.environment.merging(["MERIDIAN_HOME": home.path]) { _, new in new }
    }
    process.standardOutput = output
    process.standardError = errors
    try process.run()
    let data = output.fileHandleForReading.readDataToEndOfFile()
    let message = String(decoding: errors.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
    process.waitUntilExit()
    guard process.terminationStatus == 0 else { throw Failure(errorDescription: message) }
    return data
}

@Test func showChangesOpensTheCurrentDiffFromTheRealBridge() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent("current-diff-" + UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: root) }
    let repo = root.appendingPathComponent("repo"), home = root.appendingPathComponent("home")
    try FileManager.default.createDirectory(at: repo, withIntermediateDirectories: true)
    try "before\n".write(to: repo.appendingPathComponent("readme.txt"), atomically: true, encoding: .utf8)
    _ = try execute("/usr/bin/git", ["init", "-q"], in: repo)
    _ = try execute("/usr/bin/git", ["add", "."], in: repo)
    _ = try execute("/usr/bin/git", ["-c", "user.email=t@example.invalid", "-c", "user.name=Test", "commit", "-qm", "base"], in: repo)
    let bridge = { (arguments: [String]) throws -> Data in
        try execute("/usr/bin/python3", [sources.appendingPathComponent("streams.py").path] + arguments, home: home)
    }
    let stream = String(decoding: try bridge(["create", "Diff check", repo.path, "", "claude"]), as: UTF8.self)
        .trimmingCharacters(in: .whitespacesAndNewlines)
    let worktrees = home.appendingPathComponent("worktrees")
    let worktree = worktrees.appendingPathComponent(try #require(
        try FileManager.default.contentsOfDirectory(atPath: worktrees.path).first))

    var opened = [URL]()
    let noChanges = await CurrentDiff.show(stream, run: bridge, open: { opened.append($0); return true })
    #expect(noChanges == "There are no changes since the workstream started.")
    #expect(opened.isEmpty)

    try "after\n".write(to: worktree.appendingPathComponent("readme.txt"), atomically: true, encoding: .utf8)
    try "new\n".write(to: worktree.appendingPathComponent("new.txt"), atomically: true, encoding: .utf8)
    #expect(await CurrentDiff.show(stream, run: bridge, open: { opened.append($0); return true }) == nil)
    let first = try #require(opened.last)
    #expect(first.pathExtension == "diff")
    let diff = try String(contentsOf: first, encoding: .utf8)
    #expect(diff.contains("+after") && diff.contains("+new"))

    // A second click with the file already open rewrites the same file with the latest changes.
    try "again\n".write(to: worktree.appendingPathComponent("readme.txt"), atomically: true, encoding: .utf8)
    #expect(await CurrentDiff.show(stream, run: bridge, open: { opened.append($0); return true }) == nil)
    #expect(opened.count == 2 && opened.last == first)
    #expect(try String(contentsOf: first, encoding: .utf8).contains("+again"))

    let noApp = await CurrentDiff.show(stream, run: bridge, open: { _ in false })
    #expect(noApp == "No app is set to open .diff files. The diff is at " + first.path)
}
