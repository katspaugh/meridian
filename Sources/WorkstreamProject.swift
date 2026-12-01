import Foundation

extension Stream {
    var projectPath: String {
        let path = sourceFolder.flatMap { $0.isEmpty ? nil : $0 } ?? folder
        return URL(fileURLWithPath: (path as NSString).expandingTildeInPath).standardizedFileURL.path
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
            return Self(id: path, name: label, streams: rows)
        }.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    }
}
