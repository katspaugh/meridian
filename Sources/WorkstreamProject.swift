import Foundation

extension Stream {
    var projectPath: String {
        let path = sourceFolder.flatMap { $0.isEmpty ? nil : $0 } ?? folder
        return URL(fileURLWithPath: (path as NSString).expandingTildeInPath).standardizedFileURL.path
    }
}

extension Array where Element == Stream {
    /// Workstreams that are not sub-workstreams of another.
    var topLevel: [Stream] { filter { $0.parentStream == nil } }

    /// The sidebar's own rows: top-level workstreams, plus completed sub-workstreams, which leave
    /// their parent's list for **Completed**.
    var sidebarRoots: [Stream] { filter { $0.parentStream == nil || $0.state == "Done" } }

    /// The sub-workstreams of `id`, oldest first.
    func children(of id: String) -> [Stream] {
        filter { $0.parentStream == id }.sorted { $0.created < $1.created }
    }

    /// The sub-workstreams the sidebar lists under `id`; completed ones show under **Completed** instead.
    func listedChildren(of id: String) -> [Stream] {
        children(of: id).filter { $0.state != "Done" }
    }
}

struct WorkstreamProject: Identifiable {
    let id: String
    let name: String
    let streams: [Stream]

    static func group(_ streams: [Stream]) -> [Self] {
        let groups = Dictionary(grouping: streams, by: \.projectPath)
        let names = groups.keys.map { URL(fileURLWithPath: $0).lastPathComponent }
        let counts = Dictionary(grouping: names, by: { $0.lowercased() })
        return groups.map { path, rows in
            let name = URL(fileURLWithPath: path).lastPathComponent
            let label = counts[name.lowercased(), default: []].count > 1
                ? (path as NSString).abbreviatingWithTildeInPath : name
            let ordered = rows.sorted { ($0.lastUserMessage ?? 0) > ($1.lastUserMessage ?? 0) }
            return Self(id: path, name: label, streams: ordered)
        }.sorted {
            let order = $0.name.localizedStandardCompare($1.name)
            return order == .orderedSame ? $0.id < $1.id : order == .orderedAscending
        }
    }
}
