import AppKit
import Darwin
import Foundation
import SwiftUI
import Testing
@testable import Meridian

@MainActor
@Suite("MountedTerminals", .serialized)
struct MountedTerminalsTests {
    @Test func reconcileTracksVisitedLiveTerminalsInStableOrderAndEvictsLRU() {
        var cache = MountedTerminals(limit: 3)
        let allLive: Set<String> = ["a", "b", "c", "d"]

        cache.reconcile(liveIDs: allLive, activeID: "a")
        #expect(cache.mounted == ["a"])

        cache.reconcile(liveIDs: allLive, activeID: "b")
        cache.reconcile(liveIDs: allLive, activeID: "c")
        #expect(cache.mounted == ["a", "b", "c"])

        // Re-activating "a" refreshes its recency without shuffling ZStack order.
        cache.reconcile(liveIDs: allLive, activeID: "a")
        #expect(cache.mounted == ["a", "b", "c"])

        // Adding "d" exceeds limit=3 and evicts "b" (least recently used), keeping "a" and "c" in order.
        cache.reconcile(liveIDs: allLive, activeID: "d")
        #expect(cache.mounted == ["a", "c", "d"])

        // Leaving workstreams (activeID == nil) keeps live terminals mounted, e.g. for Workflow/Bots or Mark complete -> Reopen.
        cache.reconcile(liveIDs: allLive, activeID: nil)
        #expect(cache.mounted == ["a", "c", "d"])

        // Non-live terminals are pruned immediately on refresh.
        cache.reconcile(liveIDs: ["a", "d"], activeID: nil)
        #expect(cache.mounted == ["a", "d"])

        // Explicit eviction drops the terminal immediately.
        cache.evict("a")
        #expect(cache.mounted == ["d"])
    }

    @Test func reconcilePreMountsSelectedStreamSiblingsAndProtectsThemOnEviction() {
        var cache = MountedTerminals(limit: 3)
        let allLive: Set<String> = ["a1", "a2", "b1", "c1"]

        // Selecting stream A pre-mounts both live sibling tabs while leaving stream B unmounted.
        cache.reconcile(liveIDs: allLive, preferredIDs: ["a1", "a2"], activeID: "a1")
        #expect(cache.mounted == ["a1", "a2"])

        // Visiting stream B keeps A's siblings mounted up to limit=3.
        cache.reconcile(liveIDs: allLive, preferredIDs: ["b1"], activeID: "b1")
        #expect(cache.mounted == ["a1", "a2", "b1"])

        // Visiting stream C exceeds limit=3 and evicts a2 (unvisited sibling) rather than visited a1 or b1.
        cache.reconcile(liveIDs: allLive, preferredIDs: ["c1"], activeID: "c1")
        #expect(cache.mounted == ["a1", "b1", "c1"])
    }

    @Test func reconcileEvictsUnvisitedSiblingBeforeVisitedTab() {
        var cache = MountedTerminals(limit: 3)
        let allLive: Set<String> = ["a1", "a2", "a3", "b1"]

        // Open A1 in a stream with three live tabs [a1, a2, a3].
        cache.reconcile(liveIDs: allLive, preferredIDs: ["a1", "a2", "a3"], activeID: "a1")
        #expect(cache.mounted == ["a1", "a2", "a3"])

        // Select A2: A1 stays visited and A3 remains unvisited (must not be promoted ahead of A1).
        cache.reconcile(liveIDs: allLive, preferredIDs: ["a1", "a2", "a3"], activeID: "a2")
        #expect(cache.mounted == ["a1", "a2", "a3"])

        // Visit B1: cache exceeds limit=3 and evicts unvisited A3, keeping visited A1, A2, and B1.
        cache.reconcile(liveIDs: allLive, preferredIDs: ["b1"], activeID: "b1")
        #expect(cache.mounted == ["a1", "a2", "b1"])
    }

    @Test func idsToMountIncludesNewlyActiveAndPreferredTerminalsBeforeReconcile() {
        var cache = MountedTerminals(limit: 4)
        cache.reconcile(liveIDs: ["a", "b1", "b2"], activeID: "a")

        #expect(cache.idsToMount(liveIDs: ["a", "b1", "b2"], preferredIDs: ["b1", "b2"], activeID: "b1") == ["a", "b1", "b2"])
        #expect(cache.idsToMount(liveIDs: ["a"], preferredIDs: ["b1"], activeID: "b1") == ["a"])
    }

    @Test func botsFilterExcludesReviewerAndPausedOnDemandBots() {
        let bots = [
            SoulBot(id: "manager", name: "Manager", description: "", enabled: true, due: false,
                    hasWorker: true, lastActivity: nil, errors: [], streams: []),
            SoulBot(id: "reviewer", name: "Reviewer", description: "", enabled: true, due: false,
                    hasWorker: true, lastActivity: nil, errors: [], streams: []),
            SoulBot(id: "custom-paused", name: "Paused", description: "", enabled: false, due: false,
                    hasWorker: false, lastActivity: nil, errors: [], streams: []),
            SoulBot(id: "custom-on", name: "Active", description: "", enabled: true, due: false,
                    hasWorker: false, lastActivity: nil, errors: [], streams: []),
        ]
        var cache = MountedTerminals(limit: 4)
        let live: Set<String> = ["manager", "custom-on"]
        cache.reconcile(liveIDs: live, activeID: "manager")
        #expect(cache.bots(from: bots, activeID: "custom-on").map(\.id) == ["manager", "custom-on"])
        #expect(cache.bots(from: bots, activeID: "reviewer").map(\.id) == ["manager"])
        #expect(cache.bots(from: bots, activeID: "custom-paused").map(\.id) == ["manager"])
    }

    @Test func switchingStreamsAndPanesKeepsSingleDtachConnectionAndSurfaceInstance() async throws {
        let socketA1 = try CountingDtachSocket()
        let socketA2 = try CountingDtachSocket()
        let socketB = try CountingDtachSocket()
        defer {
            socketA1.close()
            socketA2.close()
            socketB.close()
        }

        let model = MountedDeckModel(
            entries: [
                .init(streamID: "stream-a", terminalID: "term-a1", socket: socketA1.path, live: true),
                .init(streamID: "stream-a", terminalID: "term-a2", socket: socketA2.path, live: true),
                .init(streamID: "stream-b", terminalID: "term-b", socket: socketB.path, live: true),
            ],
            selectedStreamID: "stream-a",
            selectedTerminalByStream: ["stream-a": "term-a1", "stream-b": "term-b"],
            showingWorkstream: true,
            completedStreams: []
        )

        let host = NSHostingView(rootView: MountedDeckView(model: model))
        let frame = NSRect(x: -10000, y: -10000, width: 480, height: 320)
        host.frame = frame

        let window = NSWindow(contentRect: frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.makeKeyAndOrderFront(nil)
        defer { window.orderOut(nil) }
        window.layoutIfNeeded()

        // 1. Opening Stream A pre-mounts both live siblings (term-a1, term-a2), leaves Stream B unmounted,
        // and automatically focuses the visible active tab (viewA1) without manual makeFirstResponder.
        let viewA1 = try await waitForSingleVisibleView(in: host, window: window, label: "step1-streamA") {
            socketA1.acceptCount == 1
                && socketA2.acceptCount == 1
                && (window.firstResponder as? WorkstreamTerminalView).map { !$0.isHidden } == true
        }
        #expect(socketA1.acceptCount == 1)
        #expect(socketA2.acceptCount == 1)
        #expect(socketB.acceptCount == 0)
        #expect(Self.findViews(of: WorkstreamTerminalView.self, in: host).count == 2)
        #expect(window.firstResponder === viewA1)

        // 1b. Switch to pre-mounted sibling term-a2: no new dtach accept, viewA2 becomes visible and takes focus.
        model.selectedTerminalByStream["stream-a"] = "term-a2"
        let viewA2 = try await waitForSingleVisibleView(in: host, window: window, label: "step1b-siblingA2") {
            viewA1.isHidden
                && (window.firstResponder as? WorkstreamTerminalView).map { !$0.isHidden && $0 !== viewA1 } == true
        }
        #expect(viewA2 !== viewA1)
        #expect(window.firstResponder === viewA2)
        #expect(socketA1.acceptCount == 1)
        #expect(socketA2.acceptCount == 1)

        // Switch back to term-a1 before leaving Stream A.
        model.selectedTerminalByStream["stream-a"] = "term-a1"
        let backToA1 = try await waitForSingleVisibleView(in: host, window: window, label: "step1c-backToA1") {
            !viewA1.isHidden && viewA2.isHidden && window.firstResponder === viewA1
        }
        #expect(backToA1 === viewA1)
        #expect(socketA1.acceptCount == 1)
        #expect(socketA2.acceptCount == 1)

        // 2. Switch to Stream B: B mounts once and automatically takes focus; A's tabs stay mounted (hidden, no reconnect).
        model.selectedStreamID = "stream-b"
        let viewB = try await waitForSingleVisibleView(in: host, window: window, label: "step2-streamB") {
            socketB.acceptCount == 1
                && viewA1.isHidden
                && viewA2.isHidden
                && (window.firstResponder as? WorkstreamTerminalView).map { !$0.isHidden && $0 !== viewA1 && $0 !== viewA2 } == true
        }
        #expect(viewB !== viewA1)
        #expect(viewB !== viewA2)
        #expect(viewA1.isHidden)
        #expect(viewA2.isHidden)
        #expect(viewA1.registeredDraggedTypes.isEmpty)
        #expect(!viewB.isHidden)
        #expect(window.firstResponder === viewB)
        #expect(socketA1.acceptCount == 1)
        #expect(socketA2.acceptCount == 1)
        #expect(socketB.acceptCount == 1)
        #expect(Self.findViews(of: WorkstreamTerminalView.self, in: host).count == 3)

        // 3. Switch away to another pane (Workflow / Bots): all terminals hide and resign first responder.
        model.showingWorkstream = false
        let hidAndResigned = await waitUntil(window: window) {
            viewA1.isHidden && viewA2.isHidden && viewB.isHidden && window.firstResponder !== viewB
        }
        #expect(hidAndResigned)
        #expect(socketA1.acceptCount == 1)
        #expect(socketA2.acceptCount == 1)
        #expect(socketB.acceptCount == 1)

        // 4. Return to Stream A with the exact same constant focusRequest UUID:
        // exact same viewA1 instance becomes visible AND retakes first responder with zero new dtach accept().
        model.selectedStreamID = "stream-a"
        model.showingWorkstream = true
        let returnedA1 = try await waitForSingleVisibleView(in: host, window: window, label: "step4-returnA1") {
            !viewA1.isHidden && viewA2.isHidden && viewB.isHidden && window.firstResponder === viewA1
        }
        #expect(returnedA1 === viewA1)
        #expect(window.firstResponder === viewA1)
        #expect(socketA1.acceptCount == 1)
        #expect(socketA2.acceptCount == 1)
        #expect(socketB.acceptCount == 1)

        // 5. Mark Stream A complete, then reopen it while dtach stays alive: still exact same viewA1, zero reconnect.
        model.completedStreams.insert("stream-a")
        let hidOnComplete = await waitUntil(window: window) {
            viewA1.isHidden && viewA2.isHidden && window.firstResponder !== viewA1
        }
        #expect(hidOnComplete)
        #expect(socketA1.acceptCount == 1)
        #expect(socketA2.acceptCount == 1)

        model.completedStreams.remove("stream-a")
        let reopenedA1 = try await waitForSingleVisibleView(in: host, window: window, label: "step5-reopenA1") {
            !viewA1.isHidden && viewA2.isHidden && window.firstResponder === viewA1
        }
        #expect(reopenedA1 === viewA1)
        #expect(window.firstResponder === viewA1)
        #expect(socketA1.acceptCount == 1)
        #expect(socketA2.acceptCount == 1)

        // 6. When Stream B exits (live == false), it is unmounted and pruned from the view hierarchy.
        model.entries[2].live = false
        let prunedB = await waitUntil(window: window) {
            Self.findViews(of: WorkstreamTerminalView.self, in: host).count == 2
        }
        #expect(prunedB)
        #expect(Self.findViews(of: WorkstreamTerminalView.self, in: host).contains { $0 === viewA1 })
        #expect(Self.findViews(of: WorkstreamTerminalView.self, in: host).contains { $0 === viewA2 })
        #expect(!Self.findViews(of: WorkstreamTerminalView.self, in: host).contains { $0 === viewB })
        #expect(socketA1.acceptCount == 1)
        #expect(socketA2.acceptCount == 1)
        #expect(socketB.acceptCount == 1)
    }

    @Test func switchingBotsInManagerViewKeepsSingleDtachConnectionAndSurfaceInstance() async throws {
        let managerSocket = try CountingDtachSocket()
        let scoutSocket = try CountingDtachSocket()
        defer {
            managerSocket.close()
            scoutSocket.close()
        }

        let managerBot = SoulBot(id: "manager", name: "Manager", description: "", enabled: true, due: false,
                                 hasWorker: true, lastActivity: nil, errors: [], streams: [])
        let scoutBot = SoulBot(id: "scout", name: "Scout", description: "", enabled: true, due: false,
                               hasWorker: true, lastActivity: nil, errors: [], streams: [])
        let model = MountedBotDeckModel(
            bots: [managerBot, scoutBot],
            sockets: ["manager": managerSocket.path, "scout": scoutSocket.path],
            selectedBotID: "manager",
            showingBots: true
        )

        let host = NSHostingView(rootView: MountedBotDeckView(model: model))
        let frame = NSRect(x: -10000, y: -10000, width: 640, height: 360)
        host.frame = frame

        let window = NSWindow(contentRect: frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.makeKeyAndOrderFront(nil)
        defer { window.orderOut(nil) }
        window.layoutIfNeeded()

        // 1. Only Manager mounts initially and automatically takes focus.
        let managerView = try await waitForSingleVisibleView(in: host, window: window, label: "bot1-manager") {
            managerSocket.acceptCount == 1
                && (window.firstResponder as? WorkstreamTerminalView).map { !$0.isHidden } == true
        }
        #expect(window.firstResponder === managerView)
        #expect(managerSocket.acceptCount == 1)
        #expect(scoutSocket.acceptCount == 0)

        // 2. Switch to Scout: Scout mounts once and takes focus; Manager stays mounted and hidden.
        model.selectedBotID = "scout"
        let scoutView = try await waitForSingleVisibleView(in: host, window: window, label: "bot2-scout") {
            scoutSocket.acceptCount == 1
                && managerView.isHidden
                && (window.firstResponder as? WorkstreamTerminalView).map { !$0.isHidden && $0 !== managerView } == true
        }
        #expect(scoutView !== managerView)
        #expect(managerView.isHidden)
        #expect(window.firstResponder === scoutView)
        #expect(managerSocket.acceptCount == 1)
        #expect(scoutSocket.acceptCount == 1)

        // 3. Switch away to Workflow (showingBots = false): both bot terminals hide and resign focus.
        model.showingBots = false
        let hidBots = await waitUntil(window: window) {
            managerView.isHidden && scoutView.isHidden && window.firstResponder !== scoutView
        }
        #expect(hidBots)

        // 4. Return to Manager: exact same managerView becomes visible and retakes focus with zero new dtach accept().
        model.selectedBotID = "manager"
        model.showingBots = true
        let returnedManager = try await waitForSingleVisibleView(in: host, window: window, label: "bot4-returnManager") {
            !managerView.isHidden && scoutView.isHidden && window.firstResponder === managerView
        }
        #expect(returnedManager === managerView)
        #expect(managerSocket.acceptCount == 1)
        #expect(scoutSocket.acceptCount == 1)
    }

    private func waitUntil(window: NSWindow, condition: () -> Bool) async -> Bool {
        for _ in 0..<80 {
            window.layoutIfNeeded()
            if condition() { return true }
            try? await Task.sleep(for: .milliseconds(25))
        }
        window.layoutIfNeeded()
        return condition()
    }

    private func waitForSingleVisibleView(
        in host: NSView,
        window: NSWindow,
        label: String,
        condition: () -> Bool
    ) async throws -> WorkstreamTerminalView {
        for _ in 0..<80 {
            window.layoutIfNeeded()
            let visible = Self.findViews(of: WorkstreamTerminalView.self, in: host).filter { !$0.isHidden }
            if visible.count == 1, condition() {
                return visible[0]
            }
            try await Task.sleep(for: .milliseconds(25))
        }
        window.layoutIfNeeded()
        let visible = Self.findViews(of: WorkstreamTerminalView.self, in: host).filter { !$0.isHidden }
        let satisfied = condition()
        #expect(visible.count == 1, "[\(label)] Expected exactly 1 visible WorkstreamTerminalView, found \(visible.count)")
        #expect(satisfied, "[\(label)] Timed out waiting for terminal deck condition")
        return try #require(visible.count == 1 && satisfied ? visible[0] : nil)
    }

    private static func findViews<T: NSView>(of type: T.Type, in root: NSView) -> [T] {
        var result: [T] = []
        if let match = root as? T { result.append(match) }
        for child in root.subviews {
            result.append(contentsOf: findViews(of: type, in: child))
        }
        return result
    }
}

private struct DeckEntry: Identifiable {
    let streamID: String
    let terminalID: String
    let socket: String
    var live: Bool
    var id: String { terminalID }
}

@MainActor
private final class MountedDeckModel: ObservableObject {
    @Published var entries: [DeckEntry]
    @Published var selectedStreamID: String
    @Published var selectedTerminalByStream: [String: String]
    @Published var showingWorkstream: Bool
    @Published var completedStreams: Set<String>

    init(
        entries: [DeckEntry],
        selectedStreamID: String,
        selectedTerminalByStream: [String: String],
        showingWorkstream: Bool,
        completedStreams: Set<String>
    ) {
        self.entries = entries
        self.selectedStreamID = selectedStreamID
        self.selectedTerminalByStream = selectedTerminalByStream
        self.showingWorkstream = showingWorkstream
        self.completedStreams = completedStreams
    }

    var liveIDs: Set<String> { Set(entries.filter(\.live).map(\.terminalID)) }

    var preferredIDs: [String] {
        guard showingWorkstream, !completedStreams.contains(selectedStreamID) else { return [] }
        return entries.filter { $0.streamID == selectedStreamID && $0.live }.map(\.terminalID)
    }

    var activeID: String? {
        guard showingWorkstream, !completedStreams.contains(selectedStreamID) else { return nil }
        if let chosen = selectedTerminalByStream[selectedStreamID],
           entries.contains(where: { $0.streamID == selectedStreamID && $0.terminalID == chosen && $0.live }) {
            return chosen
        }
        return entries.first { $0.streamID == selectedStreamID && $0.live }?.terminalID
    }
}

@MainActor
private struct MountedDeckView: View {
    @ObservedObject var model: MountedDeckModel
    @State private var cache = MountedTerminals()
    // Keep focusRequest constant so the test proves returning visibility itself restores first responder.
    private let constantFocusRequest = UUID()

    var body: some View {
        let byID = Dictionary(uniqueKeysWithValues: model.entries.filter(\.live).map {
            (
                $0.terminalID,
                MountedWorkstreamTerminal(
                    streamID: $0.streamID,
                    terminal: WorkstreamTerminal(
                        id: $0.terminalID, title: $0.terminalID, provider: "claude", state: "Ready", detail: "",
                        session: nil, terminalSocket: $0.socket, live: $0.live, nativeView: false, agents: []
                    )
                )
            )
        })
        let mounted = cache.idsToMount(
            liveIDs: model.liveIDs,
            preferredIDs: model.preferredIDs,
            activeID: model.activeID
        ).compactMap { byID[$0] }
        let isDone = model.completedStreams.contains(model.selectedStreamID)
        ZStack {
            WorkstreamTerminalDeck(
                entries: mounted,
                appearance: "",
                activeStreamID: isDone ? nil : model.selectedStreamID,
                activeTerminalID: model.activeID,
                showingWorkstream: model.showingWorkstream,
                focusRequest: constantFocusRequest,
                refreshBeforeConnect: false,
                onDisconnect: { _ in },
                onRequestClose: { _ in }
            )
        }
        .frame(width: 480, height: 320)
        .onChange(of: model.activeID, initial: true) { _, _ in
            cache.reconcile(liveIDs: model.liveIDs, preferredIDs: model.preferredIDs, activeID: model.activeID)
        }
        .onChange(of: model.preferredIDs) { _, _ in
            cache.reconcile(liveIDs: model.liveIDs, preferredIDs: model.preferredIDs, activeID: model.activeID)
        }
        .onChange(of: model.liveIDs) { _, _ in
            cache.reconcile(liveIDs: model.liveIDs, preferredIDs: model.preferredIDs, activeID: model.activeID)
        }
    }
}

@MainActor
private final class MountedBotDeckModel: ObservableObject {
    @Published var bots: [SoulBot]
    let sockets: [String: String]
    @Published var selectedBotID: String
    @Published var showingBots: Bool

    init(bots: [SoulBot], sockets: [String: String], selectedBotID: String, showingBots: Bool) {
        self.bots = bots
        self.sockets = sockets
        self.selectedBotID = selectedBotID
        self.showingBots = showingBots
    }

    var liveIDs: Set<String> { Set(bots.filter { $0.id != "reviewer" && ($0.hasWorker || $0.enabled) }.map(\.id)) }
    var activeID: String? { showingBots && liveIDs.contains(selectedBotID) ? selectedBotID : nil }
}

@MainActor
private struct MountedBotDeckView: View {
    @ObservedObject var model: MountedBotDeckModel
    @StateObject private var store = ManagerStore()
    @State private var cache = MountedTerminals()
    private let constantFocusRequest = UUID()

    var body: some View {
        let mounted = cache.bots(from: model.bots, activeID: model.activeID)
        ZStack {
            ForEach(mounted) { bot in
                let visible = model.showingBots && model.selectedBotID == bot.id
                ManagerView(
                    store: store,
                    bot: bot,
                    streams: [], pulls: [:],
                    openStream: { _ in },
                    openBlocker: { _, _ in },
                    appearance: "",
                    visible: visible,
                    focusRequest: constantFocusRequest,
                    loadSocket: { id in model.sockets[id]! }
                )
                .id(bot.id)
                .opacity(visible ? 1 : 0)
                .allowsHitTesting(visible)
                .accessibilityHidden(!visible)
                .zIndex(visible ? 2 : 0)
            }
        }
        .frame(width: 640, height: 360)
        .onChange(of: model.activeID, initial: true) { _, _ in
            cache.reconcile(liveIDs: model.liveIDs, activeID: model.activeID)
        }
        .onChange(of: model.liveIDs) { _, _ in
            cache.reconcile(liveIDs: model.liveIDs, activeID: model.activeID)
        }
    }
}

/// Minimal UNIX-socket server that accepts multiple sequential clients and counts connections.
private final class CountingDtachSocket: @unchecked Sendable {
    let path: String
    private let listenFD: Int32
    private var clients: [Int32] = []
    private let lock = NSLock()
    private var accepts = 0
    private var closed = false
    private let queue = DispatchQueue(label: "meridian.test.counting-dtach", attributes: .concurrent)

    var acceptCount: Int {
        lock.lock()
        defer { lock.unlock() }
        return accepts
    }

    init() throws {
        let socketPath = "/tmp/mc-\(UUID().uuidString.prefix(12)).sock"
        path = socketPath
        unlink(socketPath)
        let fd = Darwin.socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { throw POSIXError(.EIO) }
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(socketPath.utf8)
        withUnsafeMutableBytes(of: &addr.sun_path) { raw in
            for (index, byte) in bytes.enumerated() where index < raw.count - 1 {
                raw[index] = byte
            }
        }
        let len = socklen_t(MemoryLayout<sockaddr_un>.size)
        let bound = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(fd, $0, len)
            }
        }
        guard bound == 0, Darwin.listen(fd, 8) == 0 else {
            Darwin.close(fd)
            throw POSIXError(.EIO)
        }
        listenFD = fd
        queue.async { [weak self] in self?.acceptLoop() }
    }

    private func acceptLoop() {
        while true {
            let client = Darwin.accept(listenFD, nil, nil)
            if client < 0 { return }
            lock.lock()
            if closed {
                lock.unlock()
                Darwin.close(client)
                return
            }
            accepts += 1
            clients.append(client)
            lock.unlock()

            queue.async {
                var buf = [UInt8](repeating: 0, count: 64)
                while Darwin.read(client, &buf, buf.count) > 0 {}
            }
        }
    }

    func close() {
        lock.lock()
        closed = true
        let openClients = clients
        clients.removeAll()
        lock.unlock()
        for fd in openClients { Darwin.close(fd) }
        Darwin.shutdown(listenFD, SHUT_RDWR)
        Darwin.close(listenFD)
        unlink(path)
    }
}
