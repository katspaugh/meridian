import Foundation
import Testing
@testable import Meridian

private func directories(_ names: [String]) throws -> (root: URL, paths: [String]) {
    let root = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent(UUID().uuidString)
        .resolvingSymlinksInPath()
    let paths = try names.map { name -> String in
        let url = root.appendingPathComponent(name)
        try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
        return url.standardizedFileURL.path
    }
    return (root, paths)
}

private func stream(_ id: String, folder: String, source: String? = nil, created: String = "") throws -> Meridian.Stream {
    var data: [String: Any] = [
        "id": id, "title": id, "folder": folder, "provider": "claude", "state": "Working",
        "detail": "", "reference": "", "created": created, "live": true, "nativeView": false,
        "terminals": [], "agents": [], "tasks": [], "links": []
    ]
    data["sourceFolder"] = source
    return try JSONDecoder().decode(Meridian.Stream.self, from: JSONSerialization.data(withJSONObject: data))
}

@Test func viewedWorkstreamProjectIsPreselected() throws {
    let (root, paths) = try directories(["last", "alpha", "beta"])
    defer { try? FileManager.default.removeItem(at: root) }
    let (last, alpha, beta) = (paths[0], paths[1], paths[2])
    let rows = [try stream("a", folder: alpha, created: "2"), try stream("b", folder: beta, created: "1")]
    let folders = WorkstreamProject.newStreamFolders(showingWorkstream: true, selection: "b", rows: rows,
                                                     lastFolder: last, saved: [])
    #expect(folders == [beta, last, alpha])
}

@Test func worktreeWorkstreamPreselectsItsSourceProject() throws {
    let (root, paths) = try directories(["last", "project", "worktrees/abc"])
    defer { try? FileManager.default.removeItem(at: root) }
    let (last, project, worktree) = (paths[0], paths[1], paths[2])
    let rows = [try stream("w", folder: worktree, source: project)]
    let folders = WorkstreamProject.newStreamFolders(showingWorkstream: true, selection: "w", rows: rows,
                                                     lastFolder: last, saved: [])
    #expect(folders.first == project)
    #expect(!folders.contains(worktree))
}

@Test func lastUsedFolderLeadsWhenNoWorkstreamIsOnScreen() throws {
    let (root, paths) = try directories(["last", "alpha", "saved"])
    defer { try? FileManager.default.removeItem(at: root) }
    let (last, alpha, saved) = (paths[0], paths[1], paths[2])
    let rows = [try stream("a", folder: alpha)]
    // The bots pane keeps the last workstream selected; it must not steer the default.
    let botsPane = WorkstreamProject.newStreamFolders(showingWorkstream: false, selection: "a", rows: rows,
                                                      lastFolder: last, saved: [saved])
    #expect(botsPane == [last, saved, alpha])
    let unknown = WorkstreamProject.newStreamFolders(showingWorkstream: true, selection: "gone", rows: rows,
                                                     lastFolder: last, saved: [saved])
    #expect(unknown == [last, saved, alpha])
}

@Test func missingViewedProjectFallsBackToLastUsedFolder() throws {
    let (root, paths) = try directories(["last"])
    defer { try? FileManager.default.removeItem(at: root) }
    let rows = [try stream("a", folder: root.appendingPathComponent("gone").path)]
    let folders = WorkstreamProject.newStreamFolders(showingWorkstream: true, selection: "a", rows: rows,
                                                     lastFolder: paths[0], saved: [])
    #expect(folders == [paths[0]])
}

@Test func viewedProjectLeadsPastTheRecentLimit() throws {
    let (root, paths) = try directories((0..<10).map { "f\($0)" })
    defer { try? FileManager.default.removeItem(at: root) }
    let rows = [try stream("old", folder: paths[9])]
    let folders = WorkstreamProject.newStreamFolders(showingWorkstream: true, selection: "old", rows: rows,
                                                     lastFolder: paths[0], saved: Array(paths[1..<9]))
    #expect(folders.count == 8)
    #expect(folders.first == paths[9])
}

@Test func symlinkedProjectMatchesItsListEntry() throws {
    let (root, paths) = try directories(["project"])
    defer { try? FileManager.default.removeItem(at: root) }
    let link = root.appendingPathComponent("link").path
    try FileManager.default.createSymbolicLink(atPath: link, withDestinationPath: paths[0])
    let rows = [try stream("a", folder: link + "/")]
    let folders = WorkstreamProject.newStreamFolders(showingWorkstream: true, selection: "a", rows: rows,
                                                     lastFolder: paths[0], saved: [])
    #expect(folders == [paths[0]])
}
