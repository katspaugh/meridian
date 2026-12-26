import SwiftUI
import AppKit
import GhosttyTerminal

struct Subagent: Decodable, Identifiable {
    let id, title, role: String
    let state: AgentState
    let revision: String
    let terminalID: String
}

struct WorkstreamTerminal: Decodable, Identifiable {
    let id, title, provider: String
    let state: AgentState
    let detail: String
    var nowText: String? = nil
    var nowStarted: Double? = nil
    let session, terminalSocket: String?
    let live, nativeView: Bool
    let agents: [Subagent]
    /// The agent stopped with an error rather than to ask something.
    var failed: Bool? = nil
    /// The agent ended its turn with the question it needs you for, so no dialog is open and its prompt is idle.
    var takesPrompt: Bool? = nil

    /// Whether Meridian may type a message into the agent now. The bridge checks again before it types.
    var acceptsMessage: Bool {
        [.ready, .review].contains(state) || state == .needsYou && takesPrompt == true
    }
}

struct BeadsTask: Decodable, Identifiable {
    let id, title, status: String
    let notes: String?
    let blockedReason, unblockAction: String?
    /// "owner" when a blocked task waits for the owner, "other" when for anything else; nil on older tasks.
    var waitingOn: String? = nil

    private func nonempty(_ value: String?) -> String? {
        let value = value?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return value.isEmpty ? nil : value
    }

    var blockerReason: String? {
        guard status == "blocked" else { return nil }
        return nonempty(blockedReason) ?? nonempty(notes) ?? "The agent has not recorded why this task is blocked."
    }

    var blockerAction: String? {
        guard status == "blocked" else { return nil }
        return nonempty(unblockAction) ?? "Ask the agent in this workstream what is missing and what you need to do to continue."
    }

}

struct WorkstreamLink: Decodable, Identifiable {
    let kind, label: String
    let url: URL
    var id: URL { url }
}

struct CodeGraphStatus: Decodable, Equatable {
    let state: String
    let files, symbols, edges: Int?
    let languages: [String: Int]?
    let updatedAt: Double?

    var summary: String {
        if state == "indexing" { return "Indexing…" }
        let files = files ?? 0, symbols = symbols ?? 0
        return "\(files) \(files == 1 ? "file" : "files") · \(symbols) \(symbols == 1 ? "symbol" : "symbols")"
    }

    var tooltip: String {
        let languages = (languages ?? [:]).sorted { $0.key < $1.key }.map { "\($0.key): \($0.value)" }.joined(separator: ", ")
        let updated = updatedAt.map { "Updated " + Date(timeIntervalSince1970: $0).formatted(date: .abbreviated, time: .shortened) }
        return [languages, updated ?? "", "Click refresh to rebuild the code graph"].filter { !$0.isEmpty }.joined(separator: " · ")
    }

    /// The answer of a rebuild is newer than the last snapshot, until a snapshot with a later update arrives.
    static func latest(_ a: CodeGraphStatus?, _ b: CodeGraphStatus?) -> CodeGraphStatus? {
        guard let a, let b else { return a ?? b }
        return (a.updatedAt ?? 0) >= (b.updatedAt ?? 0) ? a : b
    }
}

/// An action outside Meridian that failed, or that may have been done, in one plain line.
struct UnfinishedAction: Decodable, Identifiable {
    let key, line: String
    var id: String { key }
}

struct Stream: Decodable, Identifiable {
    let terminals: [WorkstreamTerminal]
    let agents: [Subagent]
    let tasks: [BeadsTask]
    let links: [WorkstreamLink]
    private(set) var reviewHistory: [WorkstreamReview] = []
    let pipeline: Pipeline?
    let documents: [WorkstreamDocument]
    let provider: String
    let session: String?
    let terminalSocket: String?
    let sourceFolder, worktreeBranch: String?
    let primary: LinearIssue?
    let linearQuestions: [LinearQuestion]?
    let live, nativeView: Bool
    let id, title, folder, reference: String
    let state: AgentState
    let detail, created: String
    var lastUserMessage: Double? = nil
    /// "question" for a read-only Researcher stream; the linked streams for Build this.
    var kind: String? = nil
    var fromQuestion: String? = nil
    var builtAs: String? = nil

    var isQuestion: Bool { kind == "question" }
    /// Set on a sub-workstream: the workstream that manages it.
    var parentStream: String? = nil
    var epicBranch: String? = nil
    /// Sub-workstream updates waiting for this workstream's agent.
    var queuedUpdates = 0
    var unfinished: [UnfinishedAction] = []
    /// Cached code graph summary from MERIDIAN_HOME/code-graphs.
    var codeGraph: CodeGraphStatus? = nil

    var sidebarProviders: [String] {
        let providers = Set(terminals.filter { $0.live && $0.provider != "shell" }.map(\.provider))
        return providers.isEmpty ? [provider] : providers.sorted()
    }

}

extension Stream {
    private enum CodingKeys: String, CodingKey {
        case primary, linearQuestions, lastUserMessage, reviewHistory, kind, fromQuestion, builtAs
        case terminals, agents, tasks, links, pipeline, documents, provider, session, terminalSocket
        case sourceFolder, worktreeBranch, live, nativeView, id, title, folder, reference, state, detail, created
        case parentStream, epicBranch, queuedUpdates, unfinished, codeGraph
    }

    /// A pipeline or document list the app cannot read is dropped, so it never fails the stream or the list.
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        terminals = try container.decode([WorkstreamTerminal].self, forKey: .terminals)
        agents = try container.decode([Subagent].self, forKey: .agents)
        tasks = try container.decode([BeadsTask].self, forKey: .tasks)
        links = try container.decode([WorkstreamLink].self, forKey: .links)
        reviewHistory = try container.decodeIfPresent([WorkstreamReview].self, forKey: .reviewHistory) ?? []
        primary = try container.decodeIfPresent(LinearIssue.self, forKey: .primary)
        linearQuestions = try container.decodeIfPresent([LinearQuestion].self, forKey: .linearQuestions)
        pipeline = (try? container.decodeIfPresent(Pipeline.self, forKey: .pipeline)) ?? nil
        documents = (try? container.decode([WorkstreamDocument].self, forKey: .documents)) ?? []
        provider = try container.decode(String.self, forKey: .provider)
        session = try container.decodeIfPresent(String.self, forKey: .session)
        terminalSocket = try container.decodeIfPresent(String.self, forKey: .terminalSocket)
        sourceFolder = try container.decodeIfPresent(String.self, forKey: .sourceFolder)
        worktreeBranch = try container.decodeIfPresent(String.self, forKey: .worktreeBranch)
        live = try container.decode(Bool.self, forKey: .live)
        nativeView = try container.decode(Bool.self, forKey: .nativeView)
        id = try container.decode(String.self, forKey: .id)
        title = try container.decode(String.self, forKey: .title)
        folder = try container.decode(String.self, forKey: .folder)
        reference = try container.decode(String.self, forKey: .reference)
        state = try container.decode(AgentState.self, forKey: .state)
        detail = try container.decode(String.self, forKey: .detail)
        created = try container.decode(String.self, forKey: .created)
        lastUserMessage = try container.decodeIfPresent(Double.self, forKey: .lastUserMessage)
        kind = try container.decodeIfPresent(String.self, forKey: .kind)
        fromQuestion = try container.decodeIfPresent(String.self, forKey: .fromQuestion)
        builtAs = try container.decodeIfPresent(String.self, forKey: .builtAs)
        parentStream = try container.decodeIfPresent(String.self, forKey: .parentStream)
        epicBranch = try container.decodeIfPresent(String.self, forKey: .epicBranch)
        queuedUpdates = try container.decodeIfPresent(Int.self, forKey: .queuedUpdates) ?? 0
        unfinished = try container.decodeIfPresent([UnfinishedAction].self, forKey: .unfinished) ?? []
        codeGraph = (try? container.decodeIfPresent(CodeGraphStatus.self, forKey: .codeGraph)) ?? nil
    }
}

func stateColor(_ state: AgentState) -> Color {
    switch state {
    case .needsYou: return .orange
    case .review: return .purple
    case .working: return .blue
    case .finished, .done: return .green
    case .ready, .offline, .queued, .answered, .recorded, .unknown: return .secondary
    }
}

/// The sidebar's workstream sections. What each one needs shows in its
/// workstream's status line.
enum Inbox: String, CaseIterable {
    case active = "Workstreams", done = "Completed"
    func includes(_ stream: Stream) -> Bool {
        switch self {
        case .active: return stream.state != .done
        case .done: return stream.state == .done
        }
    }
}

enum Bridge {
    /// The bridge acts for the owner. An app relaunched from an agent's terminal inherits that terminal's
    /// variables, which would make the owner's own clicks, such as Merge, look like an agent's.
    static func environment(_ base: [String: String], traced: Bool) -> [String: String] {
        var env = base
        env["MERIDIAN_TERMINAL"] = nil
        env["MERIDIAN_ISSUE"] = nil
        if traced { env["MERIDIAN_TRACE_REFRESH"] = "1" }
        return env
    }

    static func run(_ args: [String], traceRefresh: Bool = false, input: Data? = nil) async throws -> Data {
        guard await SetupCheck.toolsReady else { throw SetupError.toolsMissing }
        guard await SetupCheck.passed else { throw SetupError.setupIncomplete }
        return try await Task.detached {
            let p = Process(), output = Pipe(), stdin = Pipe()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
            p.arguments = [Bundle.main.url(forResource: "streams", withExtension: "py")!.path] + args
            let action = args[0]
            let traced = traceRefresh || ["start", "create", "open", "view-agent"].contains(action)
            let stream = ["open", "view-agent"].contains(action) ? args[1] : "-"
            let context = "action=\(action) stream=\(stream)"
            if traced { WorkstreamLog.record("\(context) spawning bridge") }
            p.environment = environment(ProcessInfo.processInfo.environment, traced: traced)
            p.standardOutput = output
            if input != nil { p.standardInput = stdin }
            let errors = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
            FileManager.default.createFile(atPath: errors.path, contents: nil)
            defer { try? FileManager.default.removeItem(at: errors) }
            let handle = try FileHandle(forWritingTo: errors)
            defer { try? handle.close() }
            p.standardError = handle
            do { try p.run() } catch {
                if traced { WorkstreamLog.record("\(context) bridge spawn failed") }
                throw error
            }
            if let input {
                stdin.fileHandleForWriting.write(input)
                try? stdin.fileHandleForWriting.close()
            }
            if traced { WorkstreamLog.record("\(context) bridge started pid=\(p.processIdentifier)") }
            let data = output.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            if traced { WorkstreamLog.record("\(context) bridge exited pid=\(p.processIdentifier) status=\(p.terminationStatus)") }
            if p.terminationStatus != 0 {
                throw NSError(domain: "Meridian", code: Int(p.terminationStatus), userInfo: [
                    NSLocalizedDescriptionKey: (try? String(contentsOf: errors, encoding: .utf8)) ?? "Command failed."
                ])
            }
            return data
        }.value
    }
}

@MainActor final class Store: ObservableObject {
    @Published var rows = [Stream]()
    @Published var busy = false
    @Published var error = ""
    @Published var loadError = ""
    @Published var pulls = [String: PullRequest]()
    /// When the shown rows were built: `list` calls and watch's snapshots both apply only if they are newer.
    private(set) var rowsBuilt = -Double.infinity
    /// Has the feed show rows built from now on. False when they did not come, and nil while it does not run.
    var askFeed: (() async -> Bool?)?
    /// What has kept rows from coming, and since when. The last ones stay, and it shows only after `patience`.
    private var failing: (since: Double, message: String)?
    static let patience = 10.0
    /// Workstreams created in this app, with when: an answer built before then cannot know them yet.
    private var created = [String: Double]()
    private let run: ([String], Bool) async throws -> Data
    private let clock: () -> Double

    init(run: @escaping ([String], Bool) async throws -> Data = { try await Bridge.run($0, traceRefresh: $1) },
         clock: @escaping () -> Double = { Date().timeIntervalSince1970 }) {
        self.run = run
        self.clock = clock
    }

    /// Shows rows built at `built` (seconds since 1970, taken before anything was read), unless newer ones are shown.
    /// Returns whether they were shown.
    @discardableResult func apply(_ rows: [Stream], built: Double) -> Bool {
        let now = clock()
        // A time in the future is from before the clock was set back.
        guard built >= rowsBuilt || rowsBuilt > now else { return false }
        rowsBuilt = built
        var shown = rows
        for (id, time) in created {
            if built >= time || time > now {
                created[id] = nil
            } else if !rows.contains(where: { $0.id == id }), let row = self.rows.first(where: { $0.id == id }) {
                shown.insert(row, at: 0)
            }
        }
        self.rows = shown
        failing = nil
        loadError = ""
        return true
    }

    /// An error from watch or `list`. It shows until rows come again, and not before they have been missing for `patience`,
    /// unless there are none to show meanwhile.
    func showError(_ message: String) {
        failing = (failing?.since ?? clock(), message)
        showOldError()
    }

    func showOldError() {
        guard let failing, loadError != failing.message,
              rowsBuilt == -.infinity || clock() - failing.since >= Self.patience else { return }
        loadError = failing.message
    }

    /// Merged pull requests no longer change, so only the others are looked up again.
    func refreshPulls(_ urls: [URL]) async {
        let pending = urls.map(\.absoluteString).filter { pulls[$0]?.state != "MERGED" }
        guard !pending.isEmpty else { return }
        let data = try? await Bridge.run(["pulls"] + pending)
        let found = data.flatMap { try? JSONDecoder().decode([String: PullRequest].self, from: $0) } ?? [:]
        guard !Task.isCancelled else { return }
        for url in pending where found[url] == nil { pulls.removeValue(forKey: url) }
        pulls.merge(found) { _, new in new }
    }
    func refresh(traced: Bool = false) async {
        let asked = await askFeed?() ?? nil
        if asked == true { return }
        let built = clock()
        do {
            let data = try await run(["list"], traced)
            // The feed came up meanwhile, and may have shown newer states.
            if asked == nil, await askFeed?() ?? nil == true { return }
            apply(try JSONDecoder().decode([Stream].self, from: data), built: built)
        } catch { if built >= rowsBuilt { showError(error.localizedDescription) } }
    }
    func perform(_ args: [String]) async -> String? {
        guard !busy else { return nil }
        busy = true
        defer { busy = false }
        do {
            let result = try await run(args, false)
            await refresh(traced: ["open", "create"].contains(args[0]))
            return String(decoding: result, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
        } catch { self.error = error.localizedDescription; return nil }
    }

    private struct StartResult: Decodable {
        let id: String
        let existing: Bool?
        let stream: Stream?
        let error: String?
    }

    func start(_ args: [String]) async -> (id: String, existing: Bool)? {
        guard !busy else { return nil }
        busy = true
        defer { busy = false }
        do {
            let data = try await run(["start"] + args, true)
            let result = try JSONDecoder().decode(StartResult.self, from: data)
            if let stream = result.stream {
                // A refresh or snapshot that read the list before creation must not remove the selected row.
                created[stream.id] = clock()
                rows = [stream] + rows.filter { $0.id != stream.id }
            } else {
                // Existing matches need their current tabs. Also recovers a failed first snapshot.
                await refresh(traced: true)
            }
            error = result.error ?? ""
            return (result.id, result.existing == true)
        } catch { self.error = error.localizedDescription; return nil }
    }
}

@MainActor
struct StreamTerminal: View {
    @State var disconnected = false
    let streamID: String
    let appearance: String
    var archive: String? = nil
    var focusRequest: UUID? = nil
    var codexChild = false
    var socket: String? = nil
    var isCodex = false
    var visible = true
    var onDisconnect: (() -> Void)? = nil
    var onRequestClose: (() -> Void)? = nil
    var sessionIdentity: String = ""
    /// Lets the bridge restart an idle agent whose session cannot show colors before the pane connects.
    var refreshBeforeConnect = false
    @State private var refreshed = false

    var body: some View {
        Group {
        if disconnected {
            Button("Reconnect terminal") { disconnected = false }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if refreshBeforeConnect, socket != nil, !refreshed {
            Color.clear.task {
                // Connect regardless: a failed check leaves the session as it was.
                _ = try? await Bridge.run(["refresh-terminal", streamID])
                refreshed = true
            }
        } else {
            ConnectedTerminal(options: self) {
                disconnected = true
                onDisconnect?()
            }
        }
        }
        // A pre-upgrade agent can exit and be replaced by a shell at the same socket path.
        .onChange(of: sessionIdentity) { disconnected = false }
    }
}

@MainActor
final class WorkstreamTerminalView: TerminalView {
    private var dropTypes: [NSPasteboard.PasteboardType] = []

    override init(frame: NSRect) {
        super.init(frame: frame)
        dropTypes = registeredDraggedTypes
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) {
        fatalError("init(coder:) has not been implemented")
    }

    override var acceptsFirstResponder: Bool {
        !isHidden && super.acceptsFirstResponder
    }

    override func becomeFirstResponder() -> Bool {
        guard !isHidden else { return false }
        return super.becomeFirstResponder()
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        if window != nil, !isHidden {
            requestFocusIfVisible()
        }
    }

    /// Acquires first responder on the next runloop turn only if this terminal is still visible.
    /// Checking `!isHidden` before calling `makeFirstResponder` prevents a stale queued focus
    /// request from a newly hidden tab from forcing the visible terminal to resign first responder.
    func requestFocusIfVisible() {
        DispatchQueue.main.async { [weak self] in
            guard let self, !self.isHidden, let window = self.window, window.attachedSheet == nil else { return }
            if window.firstResponder !== self {
                window.makeFirstResponder(self)
            }
        }
    }

    override func setSurfaceVisible(_ visible: Bool) {
        // SwiftUI's opacity(0) and allowsHitTesting(false) leave hidden ZStack tabs
        // registered as AppKit drag destinations, so drops land in the last tab.
        let wasHidden = isHidden
        isHidden = !visible
        if visible {
            if !dropTypes.isEmpty, registeredDraggedTypes.isEmpty {
                registerForDraggedTypes(dropTypes)
            }
            if wasHidden {
                requestFocusIfVisible()
            }
        } else {
            if window?.firstResponder === self {
                DispatchQueue.main.async { [weak self] in
                    guard let self, self.isHidden, self.window?.firstResponder === self else { return }
                    self.window?.makeFirstResponder(nil)
                }
            }
            if !registeredDraggedTypes.isEmpty {
                dropTypes = registeredDraggedTypes
            }
            unregisterDraggedTypes()
        }
        super.setSurfaceVisible(visible)
    }

    override func draggingEntered(_ sender: any NSDraggingInfo) -> NSDragOperation {
        isHidden ? [] : super.draggingEntered(sender)
    }

    override func draggingUpdated(_ sender: any NSDraggingInfo) -> NSDragOperation {
        isHidden ? [] : super.draggingUpdated(sender)
    }

    override func performDragOperation(_ sender: any NSDraggingInfo) -> Bool {
        isHidden ? false : super.performDragOperation(sender)
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        let modifiers = event.modifierFlags.intersection([.command, .control, .option, .shift])
        if event.type == .keyDown, modifiers == .command,
           event.charactersIgnoringModifiers?.lowercased() == "q" {
            // Ghostty handles its own bindings before the app menu. Quit belongs
            // to the host and must never be forwarded to the terminal process.
            NSApp.terminate(nil)
            return true
        }
        return super.performKeyEquivalent(with: event)
    }
}

@MainActor
private struct ConnectedTerminal: View {
    @StateObject private var terminal: TerminalViewState
    let options: StreamTerminal
    let disconnected: () -> Void

    init(options: StreamTerminal, disconnected: @escaping () -> Void) {
        self.options = options
        self.disconnected = disconnected
        _terminal = StateObject(wrappedValue: Self.makeTerminal(options, disconnected: disconnected))
    }

    private static func makeTerminal(_ options: StreamTerminal, disconnected: @escaping () -> Void) -> TerminalViewState {
        let streamID = options.streamID
        WorkstreamLog.record("stream=\(streamID) terminal controller setup begin")
        let state = TerminalViewState(controller: TerminalController(configSource: .generated(options.appearance), theme: TerminalTheme()))
        state.isSurfaceVisible = options.visible
        state.makePlatformView = { WorkstreamTerminalView(frame: .zero) }
        if let socket = options.socket {
            let session = SessionConnection(path: socket, streamID: streamID, onDisconnect: disconnected)
                .start(restoreCodexMouseReporting: options.isCodex)
            state.configuration = TerminalSurfaceOptions(backend: .inMemory(session), waitAfterCommand: false)
            return state
        }
        let bridge = Bundle.main.url(forResource: "streams", withExtension: "py")!
        let arguments = options.archive.map { [options.codexChild ? "codex-child" : "agent-archive", streamID, $0] } ?? ["attach", streamID]
        let command = (["/usr/bin/python3", bridge.path] + arguments)
            .map { "'" + $0.replacingOccurrences(of: "'", with: "'\\''") + "'" }
            .joined(separator: " ")
        state.configuration = TerminalSurfaceOptions(command: command, waitAfterCommand: false)
        WorkstreamLog.record("stream=\(streamID) terminal configured action=\(arguments[0])")
        return state
    }

    private func focusIfVisible() {
        guard options.visible else { return }
        if let view = terminal.attachedPlatformView as? WorkstreamTerminalView {
            view.requestFocusIfVisible()
        } else {
            terminal.requestFocus()
        }
    }

    var body: some View {
        TerminalSurfaceView(context: terminal)
            .onAppear {
                WorkstreamLog.record("stream=\(options.streamID) terminal surface appeared")
                terminal.onClose = { processAlive in
                    if processAlive, let close = options.onRequestClose { close() }
                    else { disconnected() }
                }
                terminal.isSurfaceVisible = options.visible
                focusIfVisible()
            }
            .onChange(of: options.focusRequest) { focusIfVisible() }
            .onChange(of: options.visible) {
                terminal.isSurfaceVisible = options.visible
                focusIfVisible()
            }
            .onDisappear { terminal.onClose = nil }
    }
}

struct MainWindowView: View {
    @ObservedObject var store: Store
    @ObservedObject var notifications: AttentionNotifications
    @ObservedObject var manager: ManagerStore
    @ObservedObject var workflow: WorkflowStore
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    private enum Pane { case workstream, meridian, workflow }
    @State private var expanded: Set<Inbox> = [.active]
    @State private var collapsedProjects: Set<String> = []
    @State private var showingIdle: Set<String> = []
    @State private var workstreamQuery = ""
    /// The open New workstream sheet: a plain workstream, a question, or Build this.
    @State private var newRequest: NewStreamRequest?
    @State private var botID = "manager"
    @State private var addingBot = false
    @State private var pane = Pane.meridian
    @State private var selection: String?
    @State private var agentSelection: String?
    @AppStorage("selectedWorkstreamTerminals") private var terminalSelections = "{}"
    @State private var archivedAgent: String?
    @State private var switching = false
    @State private var terminalFocus = UUID()
    @State private var botFocus = UUID()
    @State private var mountedTerminals = MountedTerminals()
    @State private var mountedBots = MountedTerminals()
    @State private var expandedStreams: Set<String> = []
    @State private var inspectorDestination: InspectorDestination?
    @State private var appearance: String?
    @AppStorage("inspectorVisible") private var inspectorVisible = true
    @AppStorage("botPanelVisible") private var botPanelVisible = true
    @AppStorage("workflowPanelVisible") private var workflowPanelVisible = true
    @State private var workflowNode: WorkflowNode? = .review
    @AppStorage("lastWorkstreamFolder") private var lastFolder = ""
    @AppStorage("recentWorkstreamFolders") private var recentFoldersJSON = "[]"

    private var selected: Stream? { store.rows.first { $0.id == selection } }
    private var selectedTerminalID: String? { selected.flatMap(selectedTerminal)?.id }
    private var liveWorkstreamTerminalIDs: Set<String> {
        Set(store.rows.flatMap(\.terminals).filter(\.live).map(\.id))
    }
    private var selectedStreamLiveTerminalIDs: [String] {
        guard pane == .workstream, let stream = selected, stream.state != .done else { return [] }
        return stream.terminals.filter(\.live).map(\.id)
    }
    private var activeWorkstreamTerminalID: String? {
        guard pane == .workstream, let stream = selected, stream.state != .done,
              let terminal = selectedTerminal(stream), terminal.live else { return nil }
        return terminal.id
    }
    private var liveBotIDs: Set<String> {
        Set((manager.state?.bots ?? []).filter { $0.id != "reviewer" && ($0.hasWorker || $0.enabled) }.map(\.id))
    }
    private var activeBotID: String? {
        guard pane == .meridian, let bot = selectedBot, bot.id != "reviewer",
              bot.hasWorker || bot.enabled else { return nil }
        return bot.id
    }
    private func selectedTerminal(_ stream: Stream) -> WorkstreamTerminal? {
        let choices = (try? JSONDecoder().decode([String: String].self, from: Data(terminalSelections.utf8))) ?? [:]
        return stream.terminals.first { $0.id == choices[stream.id] } ?? stream.terminals.first
    }

    private func rememberTerminal(_ terminalID: String, in stream: Stream) {
        var choices = (try? JSONDecoder().decode([String: String].self, from: Data(terminalSelections.utf8))) ?? [:]
        choices[stream.id] = terminalID
        if let data = try? JSONEncoder().encode(choices) { terminalSelections = String(decoding: data, as: UTF8.self) }
    }
    private var recentFolders: [String] { newStreamFolders(showingWorkstream: false) }

    /// Folders for the New workstream sheet, led by the viewed workstream's project when one is open.
    private func newStreamFolders(showingWorkstream: Bool) -> [String] {
        let saved = (try? JSONDecoder().decode([String].self, from: Data(recentFoldersJSON.utf8))) ?? []
        return WorkstreamProject.newStreamFolders(showingWorkstream: showingWorkstream, selection: selection,
                                                  rows: store.rows, lastFolder: lastFolder, saved: saved)
    }

    private func sidebarRow(_ stream: Stream) -> some View {
        let providers = stream.sidebarProviders
        let status = stream.status(pulls: store.pulls, in: store.rows)
        let summary = "\(stream.title) · \(stream.isQuestion ? "Question · " : "")\(stream.agentNames) · \(status.label)"
        return VStack(alignment: .leading, spacing: 3) {
            Button {
                selectTerminal(stream, agent: nil)
            } label: {
                HStack(spacing: 8) {
                    if stream.isQuestion {
                        Image(systemName: "questionmark.bubble")
                            .frame(width: 16, height: 16)
                            .help("Question · read-only")
                            .accessibilityHidden(true)
                    } else {
                    ZStack(alignment: .leading) {
                        ForEach(Array(providers.enumerated()), id: \.element) { index, provider in
                            AgentIcon(provider: provider)
                                .mask {
                                    Rectangle()
                                        .overlay {
                                            if index > 0 {
                                                // Clear the area behind the preceding icon without
                                                // painting over the sidebar or selection background.
                                                Circle()
                                                    .offset(x: 6)
                                                    .blendMode(.destinationOut)
                                            }
                                        }
                                        .compositingGroup()
                                }
                                .offset(x: -CGFloat(index) * 6)
                                .zIndex(-Double(index))
                        }
                    }
                    .frame(width: 16, height: 16, alignment: .leading)
                    }
                    Text(stream.title).lineLimit(1)
                    Spacer(minLength: 0)
                }
                .padding(.top, 3).contentShape(Rectangle())
            }
            .buttonStyle(.plain).disabled(switching)
            .accessibilityLabel(summary)
            .help(stream.title)
            Group {
                if status.isLink {
                    Button { follow(status) } label: { statusLine(status.label, color: status.color) }
                        .buttonStyle(.plain).disabled(switching)
                        .help(status.help)
                        .accessibilityLabel(stream.title + ", " + status.label)
                        .accessibilityHint(status.help)
                } else {
                    statusLine(status.label, color: status.color)
                        .help(status.help)
                        .accessibilityHidden(true)
                }
            }
            .padding(.leading, 24).padding(.bottom, 3)
        }
        .listRowBackground(selectionFill(pane == .workstream && selection == stream.id && agentSelection == nil))
    }

    private func statusLine(_ text: String, color: Color) -> some View {
        HStack(spacing: 6) {
            StatusDot(color: color, size: 6)
            Text(text).lineLimit(1)
        }
        .font(.system(size: 11.5)).foregroundStyle(color)
    }

    /// The neutral highlight a selected sidebar row sits on.
    private func selectionFill(_ selected: Bool) -> some View {
        RoundedRectangle(cornerRadius: 8).fill(selected ? Color.primary.opacity(0.08) : .clear)
            .padding(.horizontal, 8)
    }

    private func follow(_ status: StreamStatus) {
        guard let stream = store.rows.first(where: { $0.id == status.streamID }) else { return }
        switch status.target {
        case let .terminal(terminal, agent):
            rememberTerminal(terminal.id, in: stream)
            if agent != nil { expandedStreams.insert(stream.id) }
            selectTerminal(stream, agent: agent)
        case let .task(task): showInspector(task.id, in: stream)
        case let .pull(url): showInspector(url.absoluteString, in: stream)
        case .none: showInspector(nil, in: stream)
        }
    }

    /// Opens the workstream with the inspector scrolled to `anchor`.
    private func showInspector(_ anchor: String?, in stream: Stream) {
        inspectorVisible = true
        inspectorDestination = anchor.map { InspectorDestination(stream: stream.id, anchor: $0) }
        selectTerminal(stream, agent: nil)
    }

    @ViewBuilder private func streamBranch(_ stream: Stream) -> some View {
        let children = store.rows.listedChildren(of: stream.id)
        if stream.agents.isEmpty && children.isEmpty {
            sidebarRow(stream)
        } else {
            DisclosureGroup(isExpanded: Binding(
                get: {
                    expandedStreams.contains(stream.id) || children.contains { $0.id == selection }
                        || (!workstreamQuery.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !children.isEmpty)
                },
                set: { if $0 { expandedStreams.insert(stream.id) } else { expandedStreams.remove(stream.id) } }
            )) {
                ForEach(children) { child in subStreamRow(child) }
                ForEach(stream.agents) { agent in
                    Button {
                        selectTerminal(stream, agent: agent)
                    } label: {
                        HStack {
                            Image(systemName: "point.3.connected.trianglepath.dotted").foregroundStyle(stateColor(agent.state))
                            Text(agent.title).lineLimit(2)
                            Spacer(minLength: 0)
                        }.contentShape(Rectangle())
                    }
                    .buttonStyle(.plain).disabled(switching)
                    .help(agent.title + " · " + agent.state.word)
                    .listRowBackground(selectionFill(pane == .workstream && selection == stream.id && agentSelection == agent.id))
                }
            } label: { sidebarRow(stream) }
        }
    }

    /// An unfinished sub-workstream nested under the workstream that manages it.
    private func subStreamRow(_ child: Stream) -> some View {
        let status = child.status(pulls: store.pulls, in: store.rows)
        return Button {
            selectTerminal(child, agent: nil)
        } label: {
            HStack(spacing: 8) {
                AgentIcon(provider: child.provider).frame(width: 14, height: 14)
                Text(child.title).lineLimit(1)
                Spacer(minLength: 4)
                StatusDot(color: status.color, size: 6)
            }
            .padding(.vertical, 2).contentShape(Rectangle())
        }
        .buttonStyle(.plain).disabled(switching)
        .help(child.title + " · sub-workstream · " + status.label)
        .accessibilityLabel(child.title + ", sub-workstream, " + status.label)
        .listRowBackground(selectionFill(pane == .workstream && selection == child.id && agentSelection == nil))
    }

    private func selectTerminal(_ stream: Stream, agent: Subagent?) {
        guard !switching else { return }
        if let agent { rememberTerminal(agent.terminalID, in: stream) }
        pane = .workstream
        terminalFocus = UUID()
        let previousStream = selection
        selection = stream.id
        archivedAgent = nil
        if previousStream != stream.id { agentSelection = nil }
        guard let terminal = selectedTerminal(stream) else { return }
        WorkstreamLog.record("stream=\(stream.id) terminal=\(terminal.id) select provider=\(terminal.provider) live=\(terminal.live) child=\(agent != nil)")
        if terminal.provider == "codex" {
            agentSelection = agent?.id
            archivedAgent = agent?.id
            return
        }
        if let agent, !terminal.nativeView || !terminal.live || stream.state == .done || !agent.id.hasPrefix((terminal.session ?? "") + "/") {
            archivedAgent = agent.id
            agentSelection = agent.id
            return
        }
        if agent == nil && (!terminal.live || !terminal.nativeView || terminal.agents.isEmpty || stream.state == .done) {
            agentSelection = nil
            return
        }
        switching = true
        Task {
            defer { switching = false }
            do {
                let result = try await Bridge.run(["view-agent", terminal.id, agent?.id ?? ""])
                guard selection == stream.id else { return }
                agentSelection = agent?.id
                if String(decoding: result, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines) == "archive" {
                    archivedAgent = agent?.id
                }
            } catch {
                store.error = error.localizedDescription
            }
        }
    }

    private func selectWorkstreamTerminal(_ terminal: WorkstreamTerminal, in stream: Stream) {
        rememberTerminal(terminal.id, in: stream)
        agentSelection = nil
        selectTerminal(stream, agent: nil)
    }

    @discardableResult
    private func switchWorkstreamTerminal(_ direction: TerminalTabDirection) -> Bool {
        guard pane == .workstream, let stream = selected, stream.terminals.count > 1 else { return false }
        guard !switching else { return true }
        guard let next = WorkstreamTerminalBar.adjacentTerminal(
            in: stream.terminals, selectedID: selectedTerminal(stream)?.id, direction: direction
        ) else { return false }
        selectWorkstreamTerminal(next, in: stream)
        return true
    }

    private func terminalBar(_ stream: Stream) -> some View {
        WorkstreamTerminalBar(terminals: stream.terminals, selectedID: selectedTerminal(stream)?.id ?? "",
                              switching: switching, canAdd: !store.busy && !switching && stream.state != .done,
                              allowsAdd: !stream.isQuestion,
                              select: { terminal in
            selectWorkstreamTerminal(terminal, in: stream)
        }, add: { provider in addTerminal(provider, to: stream) },
                              close: { terminal in closeTerminal(terminal, in: stream) },
                              handOff: { terminal, provider in
            openTerminal(["terminal-handoff", terminal.id, provider], in: stream)
        })
    }

    private func closeTerminal(_ terminal: WorkstreamTerminal, in stream: Stream) {
        guard !store.busy, !switching else { return }
        Task {
            if await store.perform(["close-terminal", terminal.id]) != nil {
                mountedTerminals.evict(terminal.id)
                agentSelection = nil
                archivedAgent = nil
                terminalFocus = UUID()
            }
        }
    }

    private func terminalDisconnected(_ terminal: WorkstreamTerminal) {
        if terminal.id != activeWorkstreamTerminalID {
            mountedTerminals.evict(terminal.id)
        }
        Task {
            // Unlike user commands, transport cleanup must not be dropped while another action is busy.
            do {
                _ = try await Bridge.run(["terminal-exited", terminal.id])
                await store.refresh()
            } catch { store.error = error.localizedDescription }
        }
    }

    private func addTerminal(_ provider: String, to stream: Stream) {
        openTerminal(["add-terminal", stream.id, provider], in: stream)
    }

    private func openTerminal(_ command: [String], in stream: Stream) {
        Task {
            if let id = await store.perform(command), !id.isEmpty {
                rememberTerminal(id, in: stream)
                if selection == stream.id {
                    agentSelection = nil
                    archivedAgent = nil
                    terminalFocus = UUID()
                }
            }
        }
    }

    @ViewBuilder private var workstreamList: some View {
        let query = workstreamQuery.trimmingCharacters(in: .whitespacesAndNewlines)
        let hits = query.isEmpty ? store.rows : store.rows.filter {
            $0.title.localizedStandardContains(query) || $0.id.localizedStandardContains(query)
                || $0.projectPath.localizedStandardContains(query)
        }
        // Unfinished sub-workstreams appear only under their parent; a match on one reveals its parent.
        let hitIDs = Set(hits.map(\.id))
        let matches = query.isEmpty ? store.rows.sidebarRoots : store.rows.sidebarRoots.filter { stream in
            hitIDs.contains(stream.id) || store.rows.listedChildren(of: stream.id).contains { hitIDs.contains($0.id) }
        }
        ForEach(Inbox.allCases, id: \.self) { box in
            let streams = matches.filter(box.includes)
            DisclosureGroup(isExpanded: Binding(
                get: { expanded.contains(box) || (!query.isEmpty && !streams.isEmpty && (box == .active || box == .done)) },
                set: { if $0 { expanded.insert(box) } else { expanded.remove(box) } }
            )) {
                if box == .active {
                    ForEach(WorkstreamProject.group(streams)) { project in
                        DisclosureGroup(isExpanded: Binding(
                            get: { !query.isEmpty || !collapsedProjects.contains(project.id) },
                            set: { if $0 { collapsedProjects.remove(project.id) } else { collapsedProjects.insert(project.id) } }
                        )) {
                            let showIdle = !query.isEmpty || showingIdle.contains(project.id)
                            let idle = Set(project.streams.filter { $0.isIdle(pulls: store.pulls, in: store.rows) && $0.id != selection }.map(\.id))
                            ForEach(project.streams.filter { showIdle || !idle.contains($0.id) }) { stream in streamBranch(stream) }
                            if !idle.isEmpty && query.isEmpty {
                                Button(showIdle ? "Hide idle" : "Show \(idle.count) idle") {
                                    if showIdle { showingIdle.remove(project.id) } else { showingIdle.insert(project.id) }
                                }
                                .buttonStyle(.plain).font(.caption).foregroundStyle(.secondary)
                                .padding(.leading, 24)
                                .help(showIdle ? "Hide workstreams with nothing running or waiting" : "Show workstreams with nothing running or waiting")
                            }
                        } label: {
                            HStack {
                                Text(project.name).font(.system(size: 12, design: .monospaced)).lineLimit(1)
                                Spacer(minLength: 4)
                                Text("\(project.streams.count)").font(.system(size: 11)).monospacedDigit().foregroundStyle(.secondary)
                            }
                            .help(project.id)
                        }
                    }
                } else {
                    ForEach(streams) { stream in streamBranch(stream) }
                }
            } label: {
                SectionLabel(box.rawValue, count: streams.count)
            }
        }
        if !query.isEmpty && matches.isEmpty {
            Text("No matching workstreams").foregroundStyle(.secondary)
        }
    }

    private var sidebar: some View {
        VStack(spacing: 0) {
            HStack(spacing: 6) {
                Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
                    .accessibilityHidden(true)
                TextField("Search bots and workstreams", text: $workstreamQuery)
                    .textFieldStyle(.plain)
                    .onExitCommand { workstreamQuery = "" }
                if !workstreamQuery.isEmpty {
                    Button { workstreamQuery = "" } label: {
                        Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("Clear search")
                }
            }
            .padding(6)
            .background(.quaternary, in: RoundedRectangle(cornerRadius: 6))
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            List {
                if workstreamQuery.isEmpty || "Workflow".localizedStandardContains(workstreamQuery) {
                    WorkflowSidebarRow(store: workflow, selected: pane == .workflow) { openWorkflow(nil) }
                        .disabled(switching)
                }
                BotSidebar(store: manager, workingStreamIDs: Set(store.rows.filter { $0.state == .working }.map(\.id)),
                           selectedBot: pane == .meridian ? botID : nil, query: workstreamQuery, openChat: openBot,
                           addBot: { addingBot = true })
                    .disabled(switching)
                workstreamList
            }
            .animation(reduceMotion ? nil : .easeInOut(duration: 0.25),
                       value: store.rows.filter(Inbox.active.includes).compactMap(\.lastUserMessage).max())
            // Scoped to the open workstream; in bot chats it covers every workstream.
            let scope = pane == .workstream ? selected : nil
            ManagerSlot(stream: scope, streams: store.rows,
                        retro: scope == nil ? workflow.retro?.pending ?? [] : [], openRetro: {
                            // The card counts every project's proposals, so show them all.
                            workflow.project = "all"
                            openWorkflow(.standingRules)
                        },
                        asks: manager.state?.asks.filter { scope == nil ? !$0.stream.isEmpty : $0.stream == scope?.id } ?? [],
                        store: manager, openTerminal: { streamID, terminalID in
                guard let stream = store.rows.first(where: { $0.id == streamID }) else { return }
                if !terminalID.isEmpty { rememberTerminal(terminalID, in: stream) }
                openFromOverview(stream)
            })
            .id(scope?.id ?? "")
        }
        .navigationSplitViewColumnWidth(min: 205, ideal: 265, max: 360)
    }

    private var paneSubtitle: String {
        switch pane {
        case .meridian:
            guard let time = selectedBot?.lastActivity else { return selectedBot == nil ? "" : "No activity recorded yet" }
            let date = Date(timeIntervalSince1970: time)
            let stamp = Calendar.current.isDateInToday(date)
                ? date.formatted(date: .omitted, time: .shortened) : date.formatted(date: .abbreviated, time: .shortened)
            return "Last activity " + stamp
        case .workstream:
            guard let stream = selected else { return "" }
            return [stream.projectName, stream.worktreeBranch ?? ""].filter { !$0.isEmpty }.joined(separator: " · ")
        case .workflow:
            return workflow.period.caption
        }
    }

    private var panelToggleTitle: String {
        if pane == .workflow { return workflowPanelVisible && workflowNode != nil ? "Hide details" : "Show details" }
        guard pane == .meridian else { return inspectorVisible ? "Hide details" : "Show details" }
        let name = selectedBot?.id == "manager" ? "briefing" : "overview"
        if botPanelVisible { return "Hide " + name }
        let asks = manager.state?.asks.filter { $0.bot == botID }.count ?? 0
        return "Show " + name + (asks > 0 ? " (\(asks))" : "")
    }

    /// The Workflow node selection. Choosing a node opens its panel, even the node already selected
    /// after Hide details; a background click sets nil and leaves the panel setting alone.
    private var workflowSelection: Binding<WorkflowNode?> {
        Binding(get: { workflowNode }, set: { node in
            workflowNode = node
            if node != nil { workflowPanelVisible = true }
        })
    }

    private func togglePanel() {
        switch pane {
        case .meridian: botPanelVisible.toggle()
        case .workstream: inspectorVisible.toggle()
        case .workflow:
            // After a background click there is no panel to hide: show the Review node's.
            if workflowNode == nil {
                workflowNode = .review
                workflowPanelVisible = true
            } else {
                workflowPanelVisible.toggle()
            }
        }
    }

    private var windowActions: some View {
        HStack(spacing: 12) {
            if pane == .meridian, let bot = selectedBot, !botPanelVisible && bot.hasWorker && bot.id != "reviewer" {
                Button(bot.id == "manager" ? "Refresh briefing" : "Run now") {
                    Task { await manager.runBot(bot.id, manual: true) }
                }
                .buttonStyle(HeaderButtonStyle())
                .disabled(manager.running.contains(bot.id) || (bot.id != "manager" && !bot.enabled))
                .help("Run \(bot.name) now")
                Rectangle().fill(Color.primary.opacity(0.1)).frame(width: 1, height: 18)
            }
            if pane != .meridian || (selectedBot != nil && selectedBot?.id != "reviewer") {
                Button(panelToggleTitle, action: togglePanel)
                    .buttonStyle(HeaderButtonStyle())
                    .help(panelToggleTitle)
                    .keyboardShortcut("i", modifiers: [.command, .option])
            }
            Button("New workstream") { newWorkstream() }
                .buttonStyle(HeaderButtonStyle(prominent: true))
                .keyboardShortcut("n")
                .help("New workstream (⌘N)")
        }
        .padding(.horizontal, 4)
    }

    private var paneTitle: String {
        switch pane {
        case .meridian: selectedBot?.name ?? "Bots"
        case .workstream: selected?.title ?? "Workstreams"
        case .workflow: "Workflow"
        }
    }

    var body: some View {
        let streams = store.rows.filter {
            $0.state != .done || (pane == .workstream && $0.id == selection)
        }
        let urls = Set(streams.flatMap(\.pullRequestURLs))
            .sorted { $0.absoluteString < $1.absoluteString }
        VStack(spacing: 0) {
            NavigationSplitView {
                sidebar
            } detail: {
                VStack(spacing: 0) {
                    if !store.loadError.isEmpty { Text(store.loadError).foregroundStyle(.red).padding(8) }
                    BeadsMaintenanceNotice(maintenance: notifications.maintenance)
                    let showingWorkstream = pane == .workstream && selected != nil
                    let currentTerminal = selected.flatMap(selectedTerminal)
                    let workstreamEntries = mountedTerminals.workstreamTerminals(
                        from: store.rows,
                        preferredIDs: selectedStreamLiveTerminalIDs,
                        activeID: activeWorkstreamTerminalID
                    )
                    let botEntries = mountedBots.bots(
                        from: manager.state?.bots ?? [], activeID: activeBotID
                    )
                    ZStack {
                        VStack(spacing: 0) {
                            SidePanelSplit(widthKey: "inspectorWidth", defaultWidth: 285, showsPanel: inspectorVisible,
                                           range: 218...410, mainMinWidth: 260) {
                                VStack(spacing: 0) {
                                    if let stream = selected {
                                        terminalBar(stream)
                                        Divider()
                                    }
                                    ZStack {
                                        if let appearance {
                                            WorkstreamTerminalDeck(
                                                entries: workstreamEntries,
                                                appearance: appearance,
                                                activeStreamID: selected?.state != .done ? selected?.id : nil,
                                                activeTerminalID: archivedAgent == nil ? currentTerminal?.id : nil,
                                                showingWorkstream: showingWorkstream,
                                                focusRequest: terminalFocus,
                                                onDisconnect: { terminalDisconnected($0) },
                                                onRequestClose: { entry in
                                                    if let owner = store.rows.first(where: { $0.id == entry.streamID }) {
                                                        closeTerminal(entry.terminal, in: owner)
                                                    }
                                                }
                                            )
                                        }
                                        if showingWorkstream, let stream = selected {
                                            Group {
                                                if let terminal = currentTerminal {
                                                    if terminal.provider == "codex", agentSelection != nil, !terminal.live {
                                                        Text("Start the workstream terminal to open this subagent.")
                                                    } else if let archivedAgent, archivedAgent == agentSelection, let appearance {
                                                        StreamTerminal(streamID: terminal.id, appearance: appearance,
                                                                       archive: archivedAgent,
                                                                       codexChild: terminal.provider == "codex")
                                                            .id(archivedAgent)
                                                    } else if terminal.live && stream.state != .done {
                                                        if appearance == nil { ProgressView() }
                                                    } else if stream.state == .done {
                                                        Label("Completed", systemImage: "checkmark.circle")
                                                    } else {
                                                        Button("Start terminal") { Task { _ = await store.perform(["open", terminal.id]) } }
                                                            .buttonStyle(.borderedProminent).disabled(store.busy)
                                                    }
                                                } else {
                                                    Text("No terminals open. Use + to add one.").foregroundStyle(.secondary)
                                                }
                                            }
                                            .zIndex(2)
                                        }
                                    }
                                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                                }
                            } panel: {
                                if showingWorkstream, let stream = selected {
                                    inspector(stream).id(stream.id)
                                } else {
                                    Color.clear
                                }
                            }
                            // Pull requests are listed under Pull request in the inspector.
                            // Keep the issue bar's height while on another pane so switching to Bots or Workflow
                            // and back does not resize the selected stream's terminals.
                            if let stream = selected {
                                let issues = stream.links.filter { $0.kind == "github-issue" }
                                if !issues.isEmpty {
                                    Divider()
                                    ScrollView(.horizontal) {
                                        HStack(spacing: 14) {
                                            ForEach(issues) { item in
                                                Link(destination: item.url) {
                                                    Label(item.label, systemImage: "circle.hexagongrid")
                                                }
                                                .accessibilityLabel("GitHub issue " + item.label)
                                                .help(item.url.absoluteString)
                                            }
                                        }.font(.callout).padding(.horizontal, 12).padding(.vertical, 7)
                                    }.frame(maxWidth: .infinity, alignment: .leading).background(.bar)
                                }
                            }
                        }
                        .opacity(showingWorkstream ? 1 : 0)
                        .allowsHitTesting(showingWorkstream)
                        .accessibilityHidden(!showingWorkstream)
                        .zIndex(showingWorkstream ? 1 : 0)

                        ForEach(botEntries) { bot in
                            let visible = pane == .meridian && selectedBot?.id == bot.id
                            ManagerView(store: manager, bot: bot, streams: store.rows, pulls: store.pulls, openStream: openFromOverview,
                                        openBlocker: openBlocker, appearance: appearance, visible: visible,
                                        focusRequest: botFocus)
                                .id(bot.id)
                                .opacity(visible ? 1 : 0)
                                .allowsHitTesting(visible)
                                .accessibilityHidden(!visible)
                                .zIndex(visible ? 2 : 0)
                        }

                        if pane == .workflow {
                            WorkflowView(store: workflow, manager: manager, selected: workflowSelection,
                                         panelVisible: workflowPanelVisible, streams: store.rows,
                                         actions: WorkflowActions(openStream: openFromOverview, openBot: openBot,
                                                                  newWorkstream: { newWorkstream() },
                                                                  newQuestion: { newWorkstream(question: true) }))
                                .zIndex(3)
                        } else if pane == .meridian {
                            if selectedBot?.id == "reviewer" {
                                ReviewerOverview(streams: store.rows) { stream in
                                    inspectorVisible = true
                                    openFromOverview(stream)
                                }
                                .zIndex(3)
                            } else if let selectedBot, !liveBotIDs.contains(selectedBot.id) {
                                ManagerView(store: manager, bot: selectedBot, streams: store.rows, pulls: store.pulls,
                                            openStream: openFromOverview, openBlocker: openBlocker,
                                            appearance: appearance, visible: true, focusRequest: botFocus)
                                    .id(selectedBot.id)
                                    .zIndex(3)
                            } else if selectedBot == nil {
                                Group {
                                    if let error = manager.loadError {
                                        ContentUnavailableView("Couldn’t load bots", systemImage: "exclamationmark.circle",
                                                               description: Text(error))
                                    } else if manager.state?.bots.isEmpty == true {
                                        ContentUnavailableView {
                                            Label("No bots", systemImage: "bubble.left")
                                        } actions: {
                                            Button("Add bot") { addingBot = true }
                                        }
                                    } else {
                                        ProgressView("Loading bots…").frame(maxWidth: .infinity, maxHeight: .infinity)
                                    }
                                }
                                .zIndex(3)
                            }
                        } else if selected == nil {
                            Button("New workstream…") { newWorkstream() }
                                .frame(maxWidth: .infinity, maxHeight: .infinity)
                                .zIndex(3)
                        }
                    }
                }
                .navigationTitle(paneTitle)
                .navigationSubtitle(paneSubtitle)
                .toolbar {
                    // One item, so the toolbar draws no shared glass capsule around the buttons.
                    if #available(macOS 26, *) {
                        ToolbarItem(placement: .primaryAction) { windowActions }.sharedBackgroundVisibility(.hidden)
                    } else {
                        ToolbarItem(placement: .primaryAction) { windowActions }
                    }
                }
            }
            Divider()
            UsageBar()
        }
        .frame(minWidth: 720, minHeight: 440)
        .task(id: urls) {
            guard !urls.isEmpty else { return }
            while !Task.isCancelled {
                await store.refreshPulls(urls)
                do { try await Task.sleep(for: .seconds(60)) } catch { return }
            }
        }
        .focusedSceneValue(\.closeWorkstreamTerminal, closeTerminalAction)
        .focusedSceneValue(\.newQuestion, { newWorkstream(question: true) })
        .focusedSceneValue(\.openManagerChat, manager.state?.bots.contains { $0.id == "manager" } == true ? { openBot("manager") } : nil)
        .background(
            WorkstreamTabKeyMonitor(handle: switchWorkstreamTerminal)
                .frame(width: 0, height: 0)
                .allowsHitTesting(false)
                .accessibilityHidden(true)
        )
        .task {
            WorkstreamLog.record("terminal appearance load begin")
            appearance = await GhosttyAppearance.load()
            WorkstreamLog.record("terminal appearance load finished")

        }
        .onChange(of: notifications.destination, initial: true) { _, _ in selectNotification() }
        .onReceive(NotificationCenter.default.publisher(for: .openWorkflowNode)) { _ in
            if let node = WorkflowLink.take() { openWorkflow(node) }
        }
        .onAppear { if let node = WorkflowLink.take() { openWorkflow(node) } }
        #if DEBUG
        // Debug builds only, for screenshots: `-MeridianOpenWorkflow review` opens the Workflow pane at a node,
        // and `-MeridianAppearance dark` or `light` forces that appearance.
        .onAppear {
            let arguments = UserDefaults.standard.volatileDomain(forName: UserDefaults.argumentDomain)
            if let node = arguments["MeridianOpenWorkflow"] as? String {
                openWorkflow(WorkflowNode(rawValue: node))
            }
            switch arguments["MeridianAppearance"] as? String {
            case "dark": NSApp.appearance = NSAppearance(named: .darkAqua)
            case "light": NSApp.appearance = NSAppearance(named: .aqua)
            default: break
            }
        }
        #endif
        .onChange(of: pane == .workstream ? selectedTerminalID : nil, initial: true) { _, id in
            notifications.focusedTerminal = id
        }
        .onChange(of: activeWorkstreamTerminalID, initial: true) { _, _ in
            reconcileMountedWorkstreams()
        }
        .onChange(of: selectedStreamLiveTerminalIDs) { _, _ in
            reconcileMountedWorkstreams()
        }
        .onChange(of: liveWorkstreamTerminalIDs) { _, _ in
            reconcileMountedWorkstreams()
        }
        .onChange(of: activeBotID, initial: true) { _, _ in
            reconcileMountedBots()
        }
        .onChange(of: liveBotIDs) { _, _ in
            reconcileMountedBots()
        }
        .onChange(of: store.rows.map(\.id)) { _, ids in
            selectNotification()
            if !ids.contains(selection ?? "") {
                selection = store.rows.first(where: Inbox.active.includes)?.id ?? ids.first
                if selected?.state == .done { expanded.insert(.done) }
            }
        }
        .onChange(of: manager.state?.bots.map(\.id), initial: true) { _, ids in
            if let ids, !ids.contains(botID) { botID = ids.first ?? "" }
        }
        .sheet(isPresented: $addingBot) {
            BotPromptEditor(profile: nil, close: { addingBot = false }) { saved in
                openBot(saved.id)
                Task { await manager.refresh() }
            }
        }
        .sheet(item: $newRequest) { request in
            let folders = newStreamFolders(showingWorkstream: pane == .workstream)
            NewStream(store: store, folder: request.draft?.folder ?? folders.first ?? "", recentFolders: folders,
                      question: request.question, draft: request.draft) { id, folder, terminal in
                if let terminal, let stream = store.rows.first(where: { $0.id == id }) {
                    rememberTerminal(terminal, in: stream)
                }
                lastFolder = folder
                if let data = try? JSONEncoder().encode(recentFolders) {
                    recentFoldersJSON = String(decoding: data, as: UTF8.self)
                }
                pane = .workstream
                workstreamQuery = ""
                selection = id
                agentSelection = nil
                archivedAgent = nil
                if let selected { revealProject(of: selected) }
                newRequest = nil
            }
        }
        .alert("Workstream error", isPresented: Binding(get: { !store.error.isEmpty && newRequest == nil }, set: { if !$0 { store.error = "" } })) {
            Button("OK") { store.error = "" }
        } message: { Text(store.error) }
    }

    private func newWorkstream(question: Bool = false, draft: BuildDraft? = nil) {
        newRequest = NewStreamRequest(question: question, draft: draft)
    }

    /// Build this: a new workstream prefilled from the question's answer.
    private func buildFromQuestion(_ stream: Stream) {
        Task {
            do {
                let data = try await Bridge.run(["build-from-question", stream.id])
                let draft = try JSONDecoder().decode(BuildDraft.self, from: data)
                newWorkstream(draft: BuildDraft(folder: draft.folder, provider: draft.provider, brief: draft.brief,
                                                question: stream.id))
            } catch { store.error = error.localizedDescription }
        }
    }

    private var closeTerminalAction: (() -> Void)? {
        guard pane == .workstream, !store.busy, !switching,
              let stream = selected, let terminal = selectedTerminal(stream) else { return nil }
        return { closeTerminal(terminal, in: stream) }
    }

    private func revealProject(of stream: Stream) {
        collapsedProjects.remove(stream.projectPath)
        expanded.insert(stream.state == .done ? .done : .active)
    }

    private var selectedBot: SoulBot? { manager.state?.bots.first { $0.id == botID } }

    private func openBot(_ id: String) {
        guard !switching else { return }
        workstreamQuery = ""
        botID = id
        botFocus = UUID()
        pane = .meridian
    }

    private func reconcileMountedWorkstreams() {
        mountedTerminals.reconcile(
            liveIDs: liveWorkstreamTerminalIDs,
            preferredIDs: selectedStreamLiveTerminalIDs,
            activeID: activeWorkstreamTerminalID
        )
    }

    private func reconcileMountedBots() {
        mountedBots.reconcile(liveIDs: liveBotIDs, activeID: activeBotID)
    }

    /// Shows the Workflow pane, with a node's panel open when one is given.
    private func openWorkflow(_ node: WorkflowNode?) {
        guard !switching else { return }
        workstreamQuery = ""
        if let node {
            workflowNode = node
            workflowPanelVisible = true
        }
        pane = .workflow
    }

    private func openBlocker(_ stream: Stream, _ task: BeadsTask) {
        workstreamQuery = ""
        revealProject(of: stream)
        showInspector(task.id, in: stream)
    }

    private func openFromOverview(_ stream: Stream) {
        workstreamQuery = ""
        selectTerminal(stream, agent: nil)
        revealProject(of: stream)
    }

    private func selectNotification() {
        guard let id = notifications.destination,
              let stream = store.rows.first(where: { $0.id == id }) else { return }
        workstreamQuery = ""
        if let terminalID = notifications.terminalDestination {
            rememberTerminal(terminalID, in: stream)
        }
        selectTerminal(stream, agent: nil)
        revealProject(of: stream)
        notifications.destination = nil
        notifications.terminalDestination = nil
    }

    private func fork(_ stream: Stream, from checkpoint: Checkpoint, provider: String) async {
        guard let (id, _) = await store.start(["checkpoint-fork", stream.id, String(checkpoint.seq), provider]),
              let created = store.rows.first(where: { $0.id == id }) else { return }
        openFromOverview(created)
    }

    private func inspector(_ stream: Stream) -> some View {
        WorkstreamInspector(stream: stream,
                            terminal: selectedTerminal(stream), busy: store.busy, destination: $inspectorDestination,
                            status: stream.status(pulls: store.pulls, in: store.rows),
                            linked: store.rows.filter { $0.id == stream.fromQuestion || $0.id == stream.builtAs
                                || ($0.fromQuestion != nil && $0.fromQuestion == stream.id) },
                            buildThis: stream.isQuestion ? { buildFromQuestion(stream) } : nil,
                            clearPipeline: { Task { _ = await store.perform(["pipeline-reset", stream.id]) } },
                            pulls: store.pulls, viewingParent: agentSelection == nil && !switching,
                            parentTitle: stream.parentStream.flatMap { id in store.rows.first { $0.id == id }?.title },
                            children: store.rows.children(of: stream.id),
                            openStream: { id in
                                if let target = store.rows.first(where: { $0.id == id }) { selectTerminal(target, agent: nil) }
                            },
                            deliverUpdates: { Task { _ = await store.perform(["substream-deliver", stream.id]) } },
                            dismissAction: { key in Task { _ = await store.perform(["effect-dismiss", key]) } },
                            rewind: { _ = await store.perform(["checkpoint-rewind", stream.id, String($0.seq)]) },
                            fork: { await fork(stream, from: $0, provider: $1) }) { keepTasksOpen in
            let reopening = stream.state == .done
            let args = [reopening ? "reopen" : "close", stream.id] + (keepTasksOpen && !reopening ? ["--force"] : [])
            Task {
                if await store.perform(args) != nil, reopening {
                    collapsedProjects.remove(stream.projectPath)
                    expanded.insert(.active)
                }
            }
        }
    }
}

private struct CloseWorkstreamTerminalKey: FocusedValueKey {
    typealias Value = () -> Void
}

private struct OpenManagerChatKey: FocusedValueKey {
    typealias Value = () -> Void
}

private struct NewQuestionKey: FocusedValueKey {
    typealias Value = () -> Void
}

private struct CloseCommandTitleKey: FocusedValueKey {
    typealias Value = String
}

extension FocusedValues {
    var openManagerChat: (() -> Void)? {
        get { self[OpenManagerChatKey.self] }
        set { self[OpenManagerChatKey.self] = newValue }
    }

    var newQuestion: (() -> Void)? {
        get { self[NewQuestionKey.self] }
        set { self[NewQuestionKey.self] = newValue }
    }

    var closeWorkstreamTerminal: (() -> Void)? {
        get { self[CloseWorkstreamTerminalKey.self] }
        set { self[CloseWorkstreamTerminalKey.self] = newValue }
    }

    /// The close command's title in a window that closes something other than a terminal.
    var closeCommandTitle: String? {
        get { self[CloseCommandTitleKey.self] }
        set { self[CloseCommandTitleKey.self] = newValue }
    }
}

struct TerminalCommands: Commands {
    @FocusedValue(\.closeWorkstreamTerminal) private var closeTerminal
    @FocusedValue(\.openManagerChat) private var openManagerChat
    @FocusedValue(\.newQuestion) private var newQuestion
    @FocusedValue(\.closeCommandTitle) private var closeTitle
    @Environment(\.openWindow) private var openWindow
    let setup: SetupModel

    var body: some Commands {
        CommandGroup(replacing: .appTermination) {
            Button("Quit Meridian") { NSApp.terminate(nil) }
                .keyboardShortcut("q", modifiers: .command)
        }
        CommandGroup(after: .newItem) {
            Button("New Question") { newQuestion?() }
                .keyboardShortcut("n", modifiers: [.command, .shift])
                .disabled(newQuestion == nil)
            Button("Lead Home Chat") { openManagerChat?() }
                .keyboardShortcut("m", modifiers: [.command, .shift])
                .disabled(openManagerChat == nil)
            Button(closeTitle ?? "Close Terminal") { closeTerminal?() }
                .keyboardShortcut("w", modifiers: .command)
                .disabled(closeTerminal == nil)
        }
        CommandGroup(replacing: .help) {
            Button("Setup Meridian…") {
                openWindow(id: "dashboard")
                setup.show()
            }
        }
    }
}

struct NewStreamRequest: Identifiable {
    let id = UUID()
    var question = false
    var draft: BuildDraft? = nil
}

/// The New workstream sheet's prefill for Build this, from `build-from-question`.
struct BuildDraft: Decodable {
    let folder, provider, brief: String
    var question: String? = nil
}

struct NewStream: View {
    @ObservedObject var store: Store
    @Environment(\.dismiss) var dismiss
    @State var folder: String
    var recentFolders: [String]
    /// A read-only Researcher question instead of a workstream that changes files.
    @State var question = false
    var draft: BuildDraft? = nil
    var created: (String, String, String?) -> Void
    @State private var reference = ""
    @State private var questionText = ""
    @State private var questionProvider = "claude"
    @State private var brief = ""
    @State private var draftProvider = "claude"
    private var githubURL: String? {
        let value = reference.trimmingCharacters(in: .whitespacesAndNewlines)
        return value.range(of: #"(?i)^https?://github\.com/[\w.-]+/[\w.-]+/(pull|issues)/[1-9]\d*(?:[/?#].*)?$"#,
                           options: .regularExpression) == nil ? nil : value
    }
    @State private var preview: LinearPreview?
    @State private var previewed = ""
    @State private var lookupError = ""
    @State private var retry = 0

    private var validPreview: LinearPreview? { previewed == reference ? preview : nil }
    private var primaryAction: String {
        if question { return "Ask" }
        if githubURL != nil { return "Open workstream" }
        if let result = validPreview, result.existing != nil {
            return result.closed ? "Reopen workstream" : "Resume workstream"
        }
        return "Create"
    }
    @AppStorage("newStreamProvider") private var provider = "claude"
    /// The question agent and the Build this agent never change the remembered workstream agent.
    private var agent: Binding<String> {
        draft != nil ? $draftProvider : question ? $questionProvider : $provider
    }
    private var title: String {
        draft != nil ? "Build this" : question ? "New question" : "New workstream"
    }
    private var questionTitle: String {
        let line = questionText.trimmingCharacters(in: .whitespacesAndNewlines)
            .split(separator: "\n", maxSplits: 1).first.map(String.init) ?? ""
        return line.count > 80 ? String(line.prefix(79)) + "…" : line
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                Text(title).font(.title2.bold())
                Spacer()
                if draft == nil {
                    Toggle("Question", isOn: $question)
                        .toggleStyle(.switch).controlSize(.small)
                        .help("Ask about the code without changing it (⇧⌘N)")
                }
            }
            Picker("Agent", selection: agent) {
                Text("Claude Code").tag("claude")
                Text("Codex CLI").tag("codex")
                // Questions stay read-only only on Claude Code and Codex.
                if !question {
                    Text("OpenCode").tag("opencode")
                    Text("Antigravity").tag("agy")
                }
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            .fixedSize(horizontal: false, vertical: true)
            if question {
                TextField("Question", text: $questionText, prompt: Text("What do you want to know about this code?"),
                          axis: .vertical)
                    .lineLimit(3...8)
            }
            HStack {
                TextField("Working directory", text: $folder)
                Button("Choose…") {
                    let panel = NSOpenPanel()
                    if !folder.isEmpty { panel.directoryURL = URL(fileURLWithPath: folder) }
                    panel.canChooseDirectories = true
                    panel.canChooseFiles = false
                    if panel.runModal() == .OK { folder = panel.url?.path ?? "" }
                }
            }
            if !recentFolders.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Recent folders").font(.caption).foregroundStyle(.secondary)
                    ScrollView {
                        VStack(spacing: 2) {
                            ForEach(recentFolders, id: \.self) { path in
                                Button {
                                    folder = path
                                } label: {
                                    HStack(spacing: 8) {
                                        Image(systemName: "folder").foregroundStyle(.secondary)
                                        VStack(alignment: .leading, spacing: 2) {
                                            Text(URL(fileURLWithPath: path).lastPathComponent)
                                                .font(.callout).lineLimit(1)
                                            Text((path as NSString).abbreviatingWithTildeInPath)
                                                .font(.caption).foregroundStyle(.secondary)
                                                .lineLimit(1).truncationMode(.middle)
                                        }
                                        Spacer(minLength: 0)
                                        if folder == path {
                                            Image(systemName: "checkmark").foregroundStyle(Color.accentColor)
                                        }
                                    }
                                    .padding(6).contentShape(Rectangle())
                                    .background(folder == path ? Color.accentColor.opacity(0.1) : Color.clear,
                                                in: RoundedRectangle(cornerRadius: 6))
                                }
                                .buttonStyle(.plain).help(path)
                                .accessibilityLabel("Use folder \(path)")
                            }
                        }
                    }
                    .frame(height: CGFloat(min(recentFolders.count, 4)) * 48)
                }
            }
            Text(question
                 ? "The Researcher reads this folder in place and answers. It cannot edit files, build or run tests, and its answer is not reviewed."
                 : "Git repositories get a new branch and worktree shared by all terminals. Other folders are used directly.")
                .font(.caption).foregroundStyle(.secondary)
            if let draft {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Brief").font(.caption).foregroundStyle(.secondary)
                    TextEditor(text: $brief)
                        .font(.callout).frame(height: 150)
                        .overlay(RoundedRectangle(cornerRadius: 5).stroke(Color.primary.opacity(0.15)))
                    Text("Creating this workstream completes the question \(draft.question ?? "") and links the two.")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
            if !question && draft == nil {
            TextField("GitHub issue, pull request, or Linear reference (optional)", text: $reference)
                .task(id: "\(reference)|\(retry)") {
                    let value = reference
                    preview = nil
                    lookupError = ""
                    guard githubURL == nil, !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
                    do {
                        try await Task.sleep(for: .milliseconds(350))
                        let data = try await Bridge.run(["linear-preview", value])
                        let result = try JSONDecoder().decode(LinearPreview.self, from: data)
                        guard !Task.isCancelled, reference == value else { return }
                        preview = result
                        previewed = value
                    } catch {
                        if !Task.isCancelled && reference == value { lookupError = error.localizedDescription }
                    }
                }
            if let issue = validPreview?.issue {
                Text("\(issue.identifier) · \(issue.title)").fontWeight(.semibold)
                Text("\(issue.status) · \(issue.assignee)").font(.callout)
                if let existing = store.rows.first(where: { $0.id == validPreview?.existing }) {
                    Text("Workstream · \(existing.title)").font(.callout).foregroundStyle(.secondary)
                }
            } else if !lookupError.isEmpty {
                Text(lookupError).font(.callout).foregroundStyle(.secondary)
                HStack {
                    Button("Retry lookup") { retry += 1 }
                    SettingsLink { Text("Settings…") }
                    Button("Create with reference only") { start(linkOnly: true) }
                        .disabled(store.busy || folder.isEmpty)
                }
            } else if githubURL == nil && !reference.isEmpty { ProgressView().controlSize(.small) }
            }
            if !store.error.isEmpty { Text(store.error).foregroundStyle(.red) }
            HStack {
                Spacer()
                Button("Cancel") { store.error = ""; dismiss() }.keyboardShortcut(.cancelAction)
                if store.busy { ProgressView().controlSize(.small) }
                Button(primaryAction) { start() }.keyboardShortcut(.defaultAction)
                    .disabled(question || draft != nil
                              ? folder.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                                || (question ? questionTitle.isEmpty : brief.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                              : githubURL == nil && ((!reference.isEmpty && validPreview == nil) ||
                              (validPreview?.existing == nil && folder.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)))
            }.disabled(store.busy)
        }.padding(24).frame(width: 470)
        .task {
            if let draft {
                brief = draft.brief
                draftProvider = draft.provider
            }
            // Questions use the default question agent unless the owner picks another.
            if let data = try? await Bridge.run(["researcher-settings"], input: Data()),
               let settings = try? JSONDecoder().decode([String: String].self, from: data),
               let value = settings["question_provider"] {
                questionProvider = value
            }
        }
    }

    private func start(linkOnly: Bool = false) {
        let text = questionText.trimmingCharacters(in: .whitespacesAndNewlines)
        let args = question ? ["create", questionTitle, folder, "", questionProvider, "--question", "--brief", text]
            : draft.map { ["create", "", folder, "", draftProvider, "--from-question", $0.question ?? "", "--brief", brief] }
            ?? githubURL.map { ["github-open", $0, folder, provider] } ?? (!linkOnly && validPreview != nil
            ? ["linear-start", reference, folder, provider, validPreview?.existing ?? "", validPreview?.issue.id ?? "",
               validPreview?.closed == true ? "1" : "0"]
            : ["create", "", folder, reference, provider])
        Task {
            guard let (id, existing) = await store.start(args) else { retry += 1; return }
            let row = store.rows.first { $0.id == id }
            if !existing {
                created(id, row?.sourceFolder ?? folder, id)
                return
            }
            if row?.state == .done {
                created(id, row?.sourceFolder ?? folder, nil)
                return
            }
            let agents = row?.terminals.filter { $0.provider != "shell" } ?? []
            let terminal = agents.first(where: \.live) ?? agents.first
            var terminalID = terminal?.id ?? id
            if row != nil && agents.isEmpty {
                terminalID = await store.perform(["add-terminal", id, agent.wrappedValue]) ?? id
            } else if terminal?.live != true {
                _ = await store.perform(["open", terminalID])
            }
            created(id, row?.sourceFolder ?? folder, terminalID)
        }
    }
}

@main struct MeridianApp: App {
    init() {
        let defaults = UserDefaults.standard
        let domain = "local.meridian.app"
        if !defaults.bool(forKey: "didMigrateBrandPreferences"),
           let previous = defaults.persistentDomain(forName: "local.muxteroid.app") {
            var preferences = previous.merging(defaults.persistentDomain(forName: domain) ?? [:]) { _, current in current }
            preferences["didMigrateBrandPreferences"] = true
            defaults.setPersistentDomain(preferences, forName: domain)
        }
    }

    @NSApplicationDelegateAdaptor(AttentionNotifications.self) private var notifications
    @Environment(\.openWindow) private var openWindow
    var body: some Scene {
        Window("Meridian", id: "dashboard") {
            SetupGate(setup: notifications.setup) {
                MainWindowView(store: notifications.store, notifications: notifications, manager: notifications.manager,
                               workflow: notifications.workflow)
            }
        }.defaultSize(width: 1080, height: 760)
        .commands { TerminalCommands(setup: notifications.setup) }
        .onChange(of: notifications.destination) { _, id in
            if id != nil { openWindow(id: "dashboard") }
        }
        Settings {
            SetupRequired(setup: notifications.setup) { AppSettingsView(manager: notifications.manager, process: notifications.core) }
        }
        WindowGroup("Document", id: "document", for: URL.self) { $url in
            if let url { DocumentWindow(url: url) }
        }.defaultSize(width: 760, height: 820)
        .commandsRemoved()
    }
}
