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
        // Command Line Tools have git and Python but no FileMerge, so the bridge writes a .diff file
        // instead of opening FileMerge on screen.
        process.environment = ProcessInfo.processInfo.environment.merging(
            ["MERIDIAN_HOME": home.path, "DEVELOPER_DIR": commandLineTools]) { _, new in new }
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

/// Workstreams are Beads issues, so the real bridge needs `bd`.
private let hasBeads = (ProcessInfo.processInfo.environment["PATH"] ?? "").split(separator: ":")
    .contains { FileManager.default.isExecutableFile(atPath: "\($0)/bd") }

private let commandLineTools = "/Library/Developer/CommandLineTools"

@Test(.enabled(if: hasBeads, "Install Beads (bd) to run the bridge"),
      .enabled(if: FileManager.default.fileExists(atPath: commandLineTools + "/usr/bin/git"),
               "Install the Command Line Tools to run the bridge without FileMerge"))
func showChangesOpensTheCurrentDiffFromTheRealBridge() async throws {
    let root = FileManager.default.temporaryDirectory.appendingPathComponent("current-diff-" + UUID().uuidString)
    defer { try? FileManager.default.removeItem(at: root) }
    let repo = root.appendingPathComponent("repo"), home = root.appendingPathComponent("home")
    try FileManager.default.createDirectory(at: repo, withIntermediateDirectories: true)
    try "before\n".write(to: repo.appendingPathComponent("readme.txt"), atomically: true, encoding: .utf8)
    _ = try execute("/usr/bin/git", ["init", "-q"], in: repo)
    _ = try execute("/usr/bin/git", ["add", "."], in: repo)
    _ = try execute("/usr/bin/git", ["-c", "user.email=t@example.invalid", "-c", "user.name=Test", "-c", "commit.gpgsign=false",
                                     "commit", "-qm", "base"], in: repo)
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

    // A second click opens the latest changes and leaves no earlier diff behind.
    try await Task.sleep(for: .seconds(1.1))
    try "again\n".write(to: worktree.appendingPathComponent("readme.txt"), atomically: true, encoding: .utf8)
    #expect(await CurrentDiff.show(stream, run: bridge, open: { opened.append($0); return true }) == nil)
    let second = try #require(opened.last)
    #expect(opened.count == 2 && second != first && !FileManager.default.fileExists(atPath: first.path))
    #expect(try String(contentsOf: second, encoding: .utf8).contains("+again"))

    var shown = [URL]()
    let noApp = await CurrentDiff.show(stream, run: bridge, open: { shown.append($0); return false })
    #expect(noApp == "No app is set to open .diff files. The diff is at " + (shown.first?.path ?? ""))

    // With FileMerge the bridge opens it itself and replies without a file.
    let fileMerge = await CurrentDiff.show(stream, run: { _ in Data(#"{"tool":"FileMerge"}"#.utf8) },
                                           open: { opened.append($0); return true })
    #expect(fileMerge == nil && opened.count == 2)
}
