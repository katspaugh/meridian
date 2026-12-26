import SwiftUI
import MarkdownUI

/// A place in one workstream's inspector to scroll to: a task's ID or a pull request's URL.
struct InspectorDestination: Equatable {
    let stream, anchor: String
}

struct WorkstreamInspector: View {
    let stream: Stream
    let terminal: WorkstreamTerminal?
    let busy: Bool
    @Binding var destination: InspectorDestination?
    let status: StreamStatus
    /// The question this workstream was built from, or the workstream built from this question.
    let linked: [Stream]
    /// Build this, for a question workstream.
    let buildThis: (() -> Void)?
    let clearPipeline: () -> Void
    let pulls: [String: PullRequest]
    let viewingParent: Bool
    let parentTitle: String?
    let children: [Stream]
    let openStream: (String) -> Void
    let deliverUpdates: () -> Void
    let dismissAction: (String) -> Void
    let rewind: (Checkpoint) async -> Void
    let fork: (Checkpoint, _ provider: String) async -> Void
    let toggleCompletion: (_ keepTasksOpen: Bool) -> Void

    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.controlActiveState) private var controlActiveState
    @Environment(\.openWindow) private var openWindow
    @State private var sharing = false
    @State private var issueError = ""
    @State private var issueRefreshing = false
    @State private var diffLoading = false
    @State private var diffError = ""
    @State private var graphRebuilding: Set<String> = []
    @State private var rebuiltGraphs: [String: CodeGraphStatus] = [:]
    @State private var graphErrors: [String: String] = [:]

    @State private var confirmingCompletion = false
    @State private var showingAllChanges = false
    private var unfinishedTasks: [BeadsTask] { stream.tasks.filter { $0.status != "closed" } }
    private var openChildren: [Stream] { children.filter { $0.state != .done } }
    /// Most recently linked first, so the newest work stays above "Show more".
    private var changes: [WorkstreamLink] { stream.links.filter { $0.kind == "pr" }.reversed() }

    @AppStorage("workstreamDetailExpanded") private var detailExpanded = true
    @AppStorage("completedTasksExpanded") private var completedExpanded = true

    private let statusOrder = ["blocked", "in_progress", "open", "deferred", "closed"]
    private var groups: [String] {
        let statuses = Set(stream.tasks.map(\.status))
        let other = statuses.subtracting(statusOrder).sorted()
        return statusOrder.dropLast().filter(statuses.contains) + other + (statuses.contains("closed") ? ["closed"] : [])
    }

    var body: some View {
        ScrollViewReader { proxy in
            content.onChange(of: destination, initial: true) { _, target in
                guard let target, target.stream == stream.id else { return }
                if changes.firstIndex(where: { $0.url.absoluteString == target.anchor }) ?? 0 >= WorkstreamChanges.limit {
                    showingAllChanges = true
                }
                destination = nil
                // The next pass has laid out a row that "Show more" was hiding.
                Task { proxy.scrollTo(target.anchor, anchor: .top) }
            }
        }
    }

    private var content: some View {
        VStack(spacing: 0) {
            if !changes.isEmpty || stream.pipeline != nil || !stream.documents.isEmpty || stream.primary != nil || stream.links.contains(where: { $0.kind == "linear" }) {
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        if !changes.isEmpty {
                            WorkstreamChanges(links: changes, pulls: pulls, streamID: stream.id,
                                              terminal: stream.state != .done && viewingParent ? terminal : nil,
                                              showingAll: $showingAllChanges)
                            if stream.primary != nil {
                                Button("Share for review…") { sharing = true }
                            }
                            Divider()
                        }
                        issueSection
                        if stream.pipeline != nil || !stream.documents.isEmpty {
                            PipelineSection(pipeline: stream.pipeline, documents: stream.documents, clear: clearPipeline,
                                        open: { openWindow(id: "document", value: URL(fileURLWithPath: $0.path)) })
                            Divider()
                        }
                        VStack(alignment: .leading, spacing: 16) {
                            tasksHeader
                            taskList
                        }
                        checkpoints
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(16)
                }.frame(maxHeight: .infinity)
            } else {
                // In a task-only layout, keep the Tasks header above the scrolling list.
                tasksHeader.padding(16)
                ScrollView {
                    VStack(alignment: .leading, spacing: 22) {
                        taskList
                        checkpoints
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.horizontal, 16).padding(.bottom, 16)
                }.frame(maxHeight: .infinity)
            }

            Divider()
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    StatusDot(color: status.color)
                    TimelineView(.periodic(from: .now, by: 1)) { context in
                        Text(nowLine(context.date)).font(.callout.weight(.medium)).lineLimit(2)
                    }
                    Spacer(minLength: 4)
                    Text(stream.agentNames).font(.caption).foregroundStyle(.secondary)
                }
                Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 2) {
                    GridRow {
                        Text("Repo").foregroundStyle(.secondary)
                        Text(URL(fileURLWithPath: stream.sourceFolder ?? stream.folder).lastPathComponent)
                            .font(.system(size: 11.5, design: .monospaced)).lineLimit(1)
                            .help(stream.folder).accessibilityLabel(stream.folder)
                    }
                    if let branch = stream.worktreeBranch {
                        GridRow {
                            Text("Worktree").foregroundStyle(.secondary)
                            Text(branch).font(.system(size: 11.5, design: .monospaced)).lineLimit(1).truncationMode(.middle)
                                .textSelection(.enabled)
                        }
                    }
                    if let graph = CodeGraphStatus.latest(rebuiltGraphs[stream.id], stream.codeGraph),
                       graph.state == "indexing" || (graph.files ?? 0) > 0 {
                        GridRow {
                            Text("Code graph").foregroundStyle(.secondary)
                            HStack(spacing: 5) {
                                Text(graphRebuilding.contains(stream.id) ? "Indexing…" : graph.summary)
                                    .lineLimit(1)
                                Button { Task { await rebuildGraph(stream.id) } } label: {
                                    Image(systemName: "arrow.clockwise")
                                }
                                .buttonStyle(.plain)
                                .foregroundStyle(.secondary)
                                .disabled(graphRebuilding.contains(stream.id))
                                .accessibilityLabel("Rebuild code graph")
                            }
                            .help(graph.tooltip)
                        }
                        if let error = graphErrors[stream.id] {
                            GridRow {
                                Text("")
                                Text("Could not rebuild the code graph. " + error).font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                    if stream.isQuestion {
                        GridRow {
                            Text("Kind").foregroundStyle(.secondary)
                            Label("Question · read-only", systemImage: "questionmark.bubble")
                        }
                    }
                    ForEach(linked) { other in
                        GridRow {
                            Text(other.isQuestion ? "Question" : "Built in").foregroundStyle(.secondary)
                            Button(other.title) { openStream(other.id) }
                                .buttonStyle(.link).lineLimit(1)
                                .help("Open " + other.title)
                        }
                    }
                    if stream.terminals.count > 1 {
                        GridRow {
                            Text("Terminals").foregroundStyle(.secondary)
                            Text("\(stream.terminals.count) · shared task list")
                        }
                    }
                }
                .font(.caption)
                if stream.worktreeBranch != nil {
                    // The footer stays visible, so the current diff is one click away at any time.
                    Button("Show changes", systemImage: "plusminus") { Task { await showChanges() } }
                        .buttonStyle(.borderless).font(.callout).disabled(diffLoading)
                        .help("Compare everything changed since this workstream started, including uncommitted and new files, in FileMerge or your default app for .diff files")
                    if !diffError.isEmpty { Text(diffError).font(.caption).foregroundStyle(.secondary) }
                }
                if stream.primary == nil && !stream.reference.isEmpty { Text(stream.reference).font(.callout).textSelection(.enabled) }
                if let buildThis, stream.state != .done {
                    let answered = stream.terminals.contains { $0.id == stream.id && $0.state == .review }
                    Button { buildThis() } label: {
                        Label("Build this", systemImage: "hammer").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent).controlSize(.large).padding(.top, 4)
                    .disabled(busy || !answered)
                    .help(answered ? "Start a workstream that builds from this answer and complete the question"
                                   : "Available once the Researcher has answered")
                }
                if let parent = stream.parentStream {
                    Button { openStream(parent) } label: {
                        Label("Part of \(parentTitle ?? parent)", systemImage: "arrow.turn.left.up")
                    }
                    .buttonStyle(.link).font(.caption)
                    .help("Open the workstream that manages this sub-workstream")
                }
                if stream.queuedUpdates > 0 {
                    HStack {
                        Text("\(stream.queuedUpdates) \(stream.queuedUpdates == 1 ? "update" : "updates") for the parent")
                        Spacer(minLength: 4)
                        Button("Deliver") { deliverUpdates() }.disabled(busy)
                            .help("Type the waiting sub-workstream updates into this workstream's agent now")
                    }
                    .font(.caption)
                }
                ForEach(stream.unfinished) { action in
                    HStack(alignment: .firstTextBaseline) {
                        Text(action.line).lineLimit(1).truncationMode(.tail).help(action.line)
                        Spacer(minLength: 4)
                        Button("Dismiss") { dismissAction(action.key) }.disabled(busy)
                            .help("Stop showing this. Meridian does not do it again by itself.")
                    }
                    .font(.caption)
                }
                completionButton
                    .controlSize(.large)
                    .padding(.top, 4)
                    .disabled(busy)
                    .alert("Mark this workstream complete?", isPresented: $confirmingCompletion) {
                        Button("Cancel", role: .cancel) { }
                        Button("Mark complete") { toggleCompletion(true) }
                    } message: {
                        let count = unfinishedTasks.count
                        let titles = unfinishedTasks.prefix(3).map(\.title).joined(separator: "\n")
                        let remaining = count > 3 ? "\n…and \(count - 3) more" : ""
                        let tasks = count == 0 ? "" : "\(count) \(count == 1 ? "task will" : "tasks will") stay open in this workstream.\n\n\(titles)\(remaining)"
                        let subs = openChildren.isEmpty ? "" : "\(openChildren.count) \(openChildren.count == 1 ? "sub-workstream stays" : "sub-workstreams stay") open:\n" + openChildren.map(\.title).joined(separator: "\n")
                        Text([tasks, subs].filter { !$0.isEmpty }.joined(separator: "\n\n"))
                    }
            }.frame(maxWidth: .infinity, alignment: .leading).padding(16)
                .background(.bar)
        }
        .sheet(isPresented: $sharing) { LinearHandoff(stream: stream, prs: changes, pulls: pulls) }
        .task(id: stream.reference) {
            if !stream.reference.isEmpty && (stream.primary != nil || stream.links.contains { $0.kind == "linear" }) {
                await refreshIssue()
            }
        }
    }

    @ViewBuilder private var checkpoints: some View {
        if stream.worktreeBranch != nil {
            CheckpointSection(stream: stream, busy: busy, rewind: rewind, fork: fork).id(stream.id)
        }
    }

    @ViewBuilder private var completionButton: some View {
        if stream.readyToComplete(pulls: pulls) {
            // Tasks being done says nothing about sub-workstreams; open ones still need confirming.
            Button { if openChildren.isEmpty { toggleCompletion(false) } else { confirmingCompletion = true } } label: {
                Label {
                    Text("Mark complete")
                } icon: {
                    Image(systemName: "checkmark.seal.fill")
                        .symbolEffect(.breathe, isActive: !reduceMotion && !busy && controlActiveState == .key)
                }
                .frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .help("All tasks are done. Mark this workstream complete.")
            .accessibilityHint("All tasks are done.")
        } else {
            Button {
                if stream.state != .done && (!unfinishedTasks.isEmpty || !openChildren.isEmpty) {
                    confirmingCompletion = true
                } else {
                    toggleCompletion(false)
                }
            } label: {
                Text(stream.state == .done ? "Reopen" : "Mark complete").frame(maxWidth: .infinity)
            }
        }
    }

    private func showChanges() async {
        diffLoading = true
        defer { diffLoading = false }
        diffError = await CurrentDiff.show(stream.id) ?? ""
    }

    /// The Inspector may show another workstream by the time the answer comes, so everything is kept by workstream.
    private func rebuildGraph(_ id: String) async {
        guard !graphRebuilding.contains(id) else { return }
        graphRebuilding.insert(id)
        defer { graphRebuilding.remove(id) }
        do {
            rebuiltGraphs[id] = try JSONDecoder().decode(CodeGraphStatus.self, from: await Bridge.run(["graph-rebuild", id]))
            graphErrors[id] = nil
        } catch { graphErrors[id] = error.localizedDescription }
    }

    private func refreshIssue() async {
        guard !issueRefreshing else { return }
        issueRefreshing = true
        defer { issueRefreshing = false }
        do {
            _ = try await Bridge.run(["linear-refresh", stream.id])
            issueError = ""
        } catch { issueError = error.localizedDescription }
    }

    @ViewBuilder private var issueSection: some View {
        if let issue = stream.primary {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Link(issue.identifier, destination: issue.url)
                    Spacer()
                    Button { Task { await refreshIssue() } } label: { Image(systemName: "arrow.clockwise") }
                        .buttonStyle(.plain).disabled(issueRefreshing).accessibilityLabel("Refresh issue")
                }
                Text(issue.title).font(.headline)
                Text("\(issue.status) · \(issue.assignee)").font(.callout).foregroundStyle(.secondary)
                if !issue.description.isEmpty {
                    DisclosureGroup("Description and acceptance criteria") {
                        Markdown(issue.description)
                            .markdownTextStyle { FontSize(13) }
                            .markdownImageProvider(.asset).markdownInlineImageProvider(.asset)
                            .textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
                    }
                }
                if let changes = issue.changes, !changes.isEmpty {
                    Text("Changed since last review").fontWeight(.semibold)
                    ForEach(changes, id: \.self) { Text($0).textSelection(.enabled) }
                    Button("Mark reviewed") {
                        Task {
                            do { _ = try await Bridge.run(["linear-seen", stream.id, issue.revision ?? ""]) }
                            catch { issueError = error.localizedDescription }
                        }
                    }
                }
            }.font(.callout)
        }
        if !issueError.isEmpty {
            HStack {
                Text(issueError).font(.caption).foregroundStyle(.secondary)
                if !stream.reference.isEmpty {
                    Button("Retry") { Task { await refreshIssue() } }.disabled(issueRefreshing)
                }
            }
        }
        let related = stream.links.filter { $0.kind == "linear" && $0.label != stream.primary?.identifier }
        if !related.isEmpty {
            Menu {
                ForEach(related) { link in
                    Link(link.label, destination: link.url)
                }
                if stream.primary == nil && stream.reference.isEmpty {
                    Divider()
                    Menu("Set primary issue") {
                        ForEach(related) { link in
                            Button(link.label) {
                                Task {
                                    do {
                                        _ = try await Bridge.run(["linear-pin", stream.id, link.url.absoluteString])
                                        issueError = ""
                                    } catch { issueError = error.localizedDescription }
                                }
                            }
                        }
                    }
                }
            } label: {
                HStack {
                    Text("Related issues")
                    Spacer(minLength: 8)
                    Text("\(related.count) ›").monospacedDigit()
                }
                .font(.callout).foregroundStyle(.secondary)
                .frame(maxWidth: .infinity).contentShape(Rectangle())
            }
            .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden)
            .accessibilityLabel("Related issues, \(related.count)")
        }
        let replies = (stream.linearQuestions ?? []).filter { $0.reply != nil }
        if !replies.isEmpty {
            DisclosureGroup("Linear replies (\(replies.count))") {
                ForEach(replies) { thread in
                    VStack(alignment: .leading, spacing: 4) {
                        Link(thread.summary, destination: thread.url)
                        Text(thread.reply ?? "").textSelection(.enabled)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
    }

    private var tasksHeader: some View {
        let done = stream.tasks.filter { $0.status == "closed" }.count
        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline) {
                SectionLabel("Tasks")
                Spacer()
                if !stream.tasks.isEmpty {
                    Text("\(done) of \(stream.tasks.count) done")
                        .font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                }
            }
            if !stream.tasks.isEmpty {
                ThinMeter(fraction: Double(done) / Double(stream.tasks.count))
                    .accessibilityElement().accessibilityLabel("Tasks complete")
                    .accessibilityValue("\(done) of \(stream.tasks.count)")
            }
        }
    }

    private var taskList: some View {
        VStack(alignment: .leading, spacing: 14) {
            if stream.tasks.isEmpty { Text("No tasks yet").foregroundStyle(.secondary) }
            ForEach(groups.filter { $0 != "closed" }, id: \.self) { status in
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(stream.tasks.filter { $0.status == status }) { taskRow($0).id($0.id) }
                }
                .id(status)
            }
            let closed = stream.tasks.filter { $0.status == "closed" }
            if !closed.isEmpty {
                DisclosureGroup(isExpanded: $completedExpanded) {
                    VStack(alignment: .leading, spacing: 8) {
                        ForEach(closed) { taskRow($0) }
                    }
                    .padding(.top, 8)
                } label: {
                    HStack {
                        Text("Completed")
                        Spacer()
                        Text("\(closed.count)").monospacedDigit()
                    }
                    .font(.caption).foregroundStyle(.secondary)
                }
                .id("closed")
            }
            if let terminal, terminal.state != .review, !terminal.detail.isEmpty,
               terminal.detail != "Claude is continuing.", terminal.detail != "Claude is working on your request." {
                Divider()
                DisclosureGroup(isExpanded: $detailExpanded) {
                    Markdown(terminal.detail)
                        .markdownTextStyle { FontSize(13) }
                        .markdownImageProvider(.asset)
                        .markdownInlineImageProvider(.asset)
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.top, 6)
                } label: {
                    SectionLabel("Activity")
                }
            }
        }
    }

    private func nowLine(_ date: Date) -> String {
        guard let terminal, terminal.state == .working, let text = terminal.nowText, !text.isEmpty,
              let started = terminal.nowStarted else { return status.label }
        let seconds = max(0, Int(date.timeIntervalSince1970 - started))
        return "\(status.label) · \(text) · " + (seconds < 60 ? "\(seconds)s" : "\(seconds / 60)m")
    }

    private func taskRow(_ task: BeadsTask) -> some View {
        let style: (name: String, icon: String, color: Color)
        switch task.status {
        case "blocked": style = ("Blocked", "exclamationmark.octagon.fill", .orange)
        case "in_progress": style = ("In progress", "circle.lefthalf.filled", .blue)
        case "open": style = ("Open", "circle", .secondary)
        case "closed": style = ("Completed", "checkmark.circle.fill", .green)
        default: style = (task.status.replacingOccurrences(of: "_", with: " ").capitalized, "clock", .secondary)
        }
        let closed = task.status == "closed"
        return HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: style.icon).foregroundStyle(style.color)
                .font(.system(size: closed ? 11 : 13))
                .frame(width: 14)
                .accessibilityLabel(style.name)
            VStack(alignment: .leading, spacing: 8) {
                Text(task.title)
                    .font(closed ? .callout : .body.weight(.medium)).lineSpacing(2)
                    .foregroundStyle(closed ? Color.secondary : Color.primary)
                    .fixedSize(horizontal: false, vertical: true)
                    .textSelection(.enabled)
                TaskBlockerDetails(task: task)
                    .font(.callout)
                    .textSelection(.enabled)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

private struct TaskBlockerDetails: View {
    let task: BeadsTask

    var body: some View {
        if let reason = task.blockerReason, let action = task.blockerAction {
            VStack(alignment: .leading, spacing: 8) {
                VStack(alignment: .leading, spacing: 3) {
                    Text("Why it’s blocked").fontWeight(.semibold)
                    Text(reason).foregroundStyle(.secondary)
                }
                VStack(alignment: .leading, spacing: 3) {
                    Text("To unblock").fontWeight(.semibold)
                    Text(action)
                }
            }
            .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// The owner chose Xcode's FileMerge, which colours the changes, over the default app for .diff files.
enum CurrentDiff {
    private struct Shown: Decodable {
        /// A .diff file for the default app, when FileMerge is not installed.
        let file: String?
    }

    /// Shows everything changed since the workstream started. Returns the error to show, if any.
    static func show(_ streamID: String,
                     run: ([String]) async throws -> Data = { try await Bridge.run($0) },
                     open: (URL) -> Bool = { NSWorkspace.shared.open($0) }) async -> String? {
        do {
            let data = try await run(["workstream-diff", streamID])
            // Otherwise the bridge has already opened FileMerge.
            guard let path = try JSONDecoder().decode(Shown.self, from: data).file else { return nil }
            return open(URL(fileURLWithPath: path)) ? nil : "No app is set to open .diff files. The diff is at " + path
        } catch {
            return error.localizedDescription.trimmingCharacters(in: .whitespacesAndNewlines)
        }
    }
}

/// The files of a Git workstream at the start or end of an agent's turn.
struct Checkpoint: Decodable, Identifiable {
    let seq: Int
    let time: Double
    let summary: String
    var id: Int { seq }
    var date: Date { Date(timeIntervalSince1970: time) }

    static let agents = [(provider: "claude", name: "Claude"), (provider: "codex", name: "Codex"),
                         (provider: "opencode", name: "OpenCode"), (provider: "agy", name: "Antigravity")]

    static func load(_ streamID: String,
                     run: ([String]) async throws -> Data = { try await Bridge.run($0) }) async throws -> [Checkpoint] {
        try JSONDecoder().decode([Checkpoint].self, from: try await run(["checkpoint-list", streamID]))
    }

    /// Changes when a turn starts or ends. A working agent's detail changes with every tool call.
    static func reloadKey(_ stream: Stream) -> String {
        stream.terminals.map { $0.id + $0.state.word + ($0.state == .working ? "" : $0.detail) }.joined(separator: "\n")
    }
}

private struct CheckpointSection: View {
    let stream: Stream
    let busy: Bool
    let rewind: (Checkpoint) async -> Void
    let fork: (Checkpoint, _ provider: String) async -> Void

    @State private var checkpoints: [Checkpoint] = []
    @State private var error = ""
    @State private var showingAll = false
    @State private var rewinding: Checkpoint?
    private let shown = 3

    var body: some View {
        // The container stays when there is nothing to show, so its task keeps loading.
        VStack(alignment: .leading, spacing: 10) {
            if !checkpoints.isEmpty || !error.isEmpty {
                Divider()
                SectionLabel("Checkpoints")
                if !error.isEmpty { Text(error).font(.caption).foregroundStyle(.secondary) }
                ForEach(showingAll ? checkpoints : Array(checkpoints.prefix(shown))) { row($0) }
                if checkpoints.count > shown {
                    Button(showingAll ? "Show fewer" : "Show \(checkpoints.count - shown) more") { showingAll.toggle() }
                        .buttonStyle(.link).font(.caption)
                }
            }
        }
        .task(id: Checkpoint.reloadKey(stream)) { await load() }
        .alert("Rewind to this checkpoint?", isPresented: Binding(get: { rewinding != nil }, set: { if !$0 { rewinding = nil } }),
               presenting: rewinding) { checkpoint in
            Button("Cancel", role: .cancel) { }
            Button("Rewind", role: .destructive) {
                Task {
                    await rewind(checkpoint)
                    await load()
                }
            }
        } message: { checkpoint in
            Text("The files in this workstream go back to “\(checkpoint.summary)” (\(checkpoint.date.formatted(date: .abbreviated, time: .shortened))).\n\nThe current files are saved as a checkpoint first, so you can undo this. Commits and staged changes stay as they are, and the agent keeps its conversation.")
        }
    }

    private func row(_ checkpoint: Checkpoint) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(checkpoint.summary).font(.callout).lineLimit(1).help(checkpoint.summary)
            HStack(spacing: 10) {
                Text(checkpoint.date, format: .relative(presentation: .numeric, unitsStyle: .narrow))
                    .foregroundStyle(.secondary)
                    .help(checkpoint.date.formatted(date: .abbreviated, time: .standard))
                Spacer(minLength: 4)
                Button("Rewind…") { rewinding = checkpoint }
                    .buttonStyle(.borderless)
                    .disabled(busy || stream.state == .done)
                    .help("Put this workstream's files back to this checkpoint")
                    .accessibilityLabel("Rewind to " + checkpoint.summary)
                Menu("Fork…") {
                    ForEach(Checkpoint.agents, id: \.provider) { agent in
                        Button { Task { await fork(checkpoint, agent.provider) } } label: {
                            Label { Text(agent.name) } icon: { AgentIcon(provider: agent.provider) }
                        }
                    }
                }
                .menuStyle(.borderlessButton).fixedSize()
                .disabled(busy)
                .help("Start a new workstream from these files with the agent you pick")
                .accessibilityLabel("Fork from " + checkpoint.summary)
            }
            .font(.caption)
        }
    }

    private func load() async {
        do {
            let loaded = try await Checkpoint.load(stream.id)
            guard !Task.isCancelled else { return }
            checkpoints = loaded
            error = ""
        } catch {
            if !Task.isCancelled { self.error = error.localizedDescription.trimmingCharacters(in: .whitespacesAndNewlines) }
        }
    }
}
