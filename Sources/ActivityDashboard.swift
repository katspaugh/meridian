import SwiftUI

private enum ActivityStatus: String, CaseIterable {
    case attention = "Needs you", working = "Working", review = "Review", idle = "Idle", done = "Done"

    init(_ stream: Stream) {
        self = Self(rawValue: stream.displayState) ?? .idle
    }

    var symbol: String {
        switch self {
        case .attention: "bell.fill"
        case .working: "waveform.path.ecg"
        case .review: "tray.full.fill"
        case .idle: "pause.circle"
        case .done: "checkmark.circle.fill"
        }
    }
}

struct ActivityDashboard: View {
    let streams: [Stream]
    let openStream: (Stream) -> Void
    let newStream: () -> Void
    @State private var filter: ActivityStatus?
    @State private var collapsedProjects = Set<String>()

    var body: some View {
        if streams.isEmpty {
            ContentUnavailableView {
                Label("No workstreams yet", systemImage: "list.bullet")
            } description: {
                Text("Create a workstream to see project activity here.")
            } actions: {
                Button("New workstream…", action: newStream)
            }
        } else {
            let projects = WorkstreamProject.group(streams)
            let counts = Dictionary(grouping: streams, by: ActivityStatus.init).mapValues(\.count)
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 16) {
                    overview(projectCount: projects.count)
                    LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 8), count: ActivityStatus.allCases.count), spacing: 8) {
                        ForEach(ActivityStatus.allCases, id: \.self) { status in
                            statusButton(status, count: counts[status, default: 0])
                        }
                    }
                    HStack {
                        Text(filter?.rawValue ?? "Projects").font(.title3.bold())
                        Spacer()
                        if filter != nil {
                            Button("Show all") { filter = nil }.controlSize(.small)
                        }
                    }
                    if let filter, counts[filter, default: 0] == 0 {
                        Text("No workstreams with this status.").foregroundStyle(.secondary)
                    }
                    ForEach(projects) { project in
                        let members = project.streams.filter { filter == nil || ActivityStatus($0) == filter }
                        if !members.isEmpty { projectSection(project, members: members) }
                    }
                }
                .padding(20)
                .frame(maxWidth: 1200, alignment: .leading)
                .frame(maxWidth: .infinity)
            }
            .background(Color(nsColor: .windowBackgroundColor))
        }
    }

    private func overview(projectCount: Int) -> some View {
        let tasks = streams.flatMap(\.tasks)
        let finished = tasks.filter { $0.status == "closed" }.count
        return VStack(alignment: .leading, spacing: 4) {
            Text("\(streams.count) \(streams.count == 1 ? "workstream" : "workstreams") across \(projectCount) \(projectCount == 1 ? "project" : "projects")")
                .font(.title3.bold())
            if !tasks.isEmpty {
                Text("\(finished) of \(tasks.count) tasks complete").foregroundStyle(.secondary)
            }
        }
    }

    private func activityDetail(_ stream: Stream) -> String? {
        switch ActivityStatus(stream) {
        case .attention:
            if let blocker = stream.tasks.first(where: { $0.status == "blocked" }) {
                return "Blocked · " + blocker.title
            }
            return stream.detail.isEmpty ? nil : stream.detail
        case .working:
            let terminal = stream.terminals.first { $0.state == "Working" && !($0.nowText ?? "").isEmpty }
            return terminal?.nowText ?? stream.tasks.first { $0.status == "in_progress" }?.title
        case .review, .idle, .done:
            return nil
        }
    }

    private func statusButton(_ status: ActivityStatus, count: Int) -> some View {
        Button {
            filter = filter == status ? nil : status
        } label: {
            VStack(alignment: .leading, spacing: 5) {
                HStack {
                    Image(systemName: status.symbol).foregroundStyle(stateColor(status.rawValue))
                    Spacer(minLength: 4)
                    Text("\(count)").monospacedDigit().font(.title3.weight(.semibold))
                }
                Text(status.rawValue).font(.callout)
            }
            .padding(10).frame(maxWidth: .infinity, alignment: .leading)
            .background(.background.secondary, in: RoundedRectangle(cornerRadius: 8))
            .overlay {
                if filter == status {
                    RoundedRectangle(cornerRadius: 8).strokeBorder(Color.accentColor, lineWidth: 2)
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(status.rawValue), \(count) workstreams")
        .accessibilityAddTraits(filter == status ? .isSelected : [])
        .help("Filter by \(status.rawValue)")
    }

    private func projectSection(_ project: WorkstreamProject, members: [Stream]) -> some View {
        DisclosureGroup(isExpanded: Binding(
            get: { !collapsedProjects.contains(project.id) },
            set: { if $0 { collapsedProjects.remove(project.id) } else { collapsedProjects.insert(project.id) } }
        )) {
            ForEach(members) { stream in
                Divider()
                Button { openStream(stream) } label: {
                    HStack {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(stream.title).lineLimit(2)
                            if let detail = activityDetail(stream) {
                                Text(detail).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                            }
                        }
                        Spacer(minLength: 8)
                        Label(stream.displayState, systemImage: ActivityStatus(stream).symbol)
                            .font(.caption).foregroundStyle(stateColor(stream.displayState))
                        Image(systemName: "chevron.right").font(.caption2).foregroundStyle(.tertiary)
                    }
                    .padding(.vertical, 5).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        } label: {
            HStack {
                Label(project.name, systemImage: "folder").font(.headline)
                Spacer()
                Text("\(members.count)").monospacedDigit().foregroundStyle(.secondary)
            }
            .help(project.id)
        }
        .padding(12)
        .background(.background.secondary, in: RoundedRectangle(cornerRadius: 9))
    }
}
