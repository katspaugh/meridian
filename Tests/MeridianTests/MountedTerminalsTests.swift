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

    @Test func idsToMountIncludesNewlyActiveTerminalImmediatelyBeforeReconcile() {
        var cache = MountedTerminals(limit: 4)
        cache.reconcile(liveIDs: ["a", "b"], activeID: "a")

        #expect(cache.idsToMount(liveIDs: ["a", "b"], activeID: "b") == ["a", "b"])
        #expect(cache.idsToMount(liveIDs: ["a"], activeID: "b") == ["a"])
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
        let socketA = try CountingDtachSocket()
        let socketB = try CountingDtachSocket()
        defer {
            socketA.close()
            socketB.close()
        }

        let model = MountedDeckModel(
            entries: [
                .init(streamID: "stream-a", terminalID: "term-a", socket: socketA.path, live: true),
                .init(streamID: "stream-b", terminalID: "term-b", socket: socketB.path, live: true),
            ],
            selectedStreamID: "stream-a",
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

        // 1. Only Stream A mounts initially (lazy mount).
        let viewA = try await waitForSingleVisibleView(in: host, window: window) {
            socketA.acceptCount == 1
        }
        #expect(socketA.acceptCount == 1)
        #expect(socketB.acceptCount == 0)
        #expect(Self.findViews(of: WorkstreamTerminalView.self, in: host).count == 1)

        // Focus Stream A so we can verify hiding resigns first responder.
        #expect(window.makeFirstResponder(viewA))
        #expect(window.firstResponder === viewA)

        // 2. Switch to Stream B: B mounts once, A stays mounted (hidden, no reconnect).
        model.selectedStreamID = "stream-b"
        let viewB = try await waitForSingleVisibleView(in: host, window: window) {
            socketB.acceptCount == 1
        }
        #expect(viewB !== viewA)
        #expect(viewA.isHidden)
        #expect(viewA.registeredDraggedTypes.isEmpty)
        #expect(!viewB.isHidden)
        #expect(socketA.acceptCount == 1)
        #expect(socketB.acceptCount == 1)
        #expect(Self.findViews(of: WorkstreamTerminalView.self, in: host).count == 2)

        // 3. Switch away to another pane (Workflow / Bots): both terminals hide and resign first responder.
        #expect(window.makeFirstResponder(viewB))
        model.showingWorkstream = false
        for _ in 0..<40 {
            window.layoutIfNeeded()
            if viewA.isHidden, viewB.isHidden, window.firstResponder !== viewB { break }
            try await Task.sleep(for: .milliseconds(25))
        }
        #expect(viewA.isHidden)
        #expect(viewB.isHidden)
        #expect(window.firstResponder !== viewB)
        #expect(socketA.acceptCount == 1)
        #expect(socketB.acceptCount == 1)

        // 4. Return to Stream A: exact same viewA instance becomes visible with zero new dtach accept().
        model.selectedStreamID = "stream-a"
        model.showingWorkstream = true
        let returnedA = try await waitForSingleVisibleView(in: host, window: window) {
            !viewA.isHidden && viewB.isHidden
        }
        #expect(returnedA === viewA)
        #expect(socketA.acceptCount == 1)
        #expect(socketB.acceptCount == 1)

        // 5. Mark Stream A complete, then reopen it while dtach stays alive: still exact same viewA, zero reconnect.
        model.completedStreams.insert("stream-a")
        for _ in 0..<40 {
            window.layoutIfNeeded()
            if viewA.isHidden { break }
            try await Task.sleep(for: .milliseconds(25))
        }
        #expect(viewA.isHidden)
        #expect(socketA.acceptCount == 1)

        model.completedStreams.remove("stream-a")
        let reopenedA = try await waitForSingleVisibleView(in: host, window: window) {
            !viewA.isHidden
        }
        #expect(reopenedA === viewA)
        #expect(socketA.acceptCount == 1)

        // 6. When Stream B exits (live == false), it is unmounted and pruned from the view hierarchy.
        model.entries[1].live = false
        for _ in 0..<40 {
            window.layoutIfNeeded()
            if Self.findViews(of: WorkstreamTerminalView.self, in: host).count == 1 { break }
            try await Task.sleep(for: .milliseconds(25))
        }
        let remaining = Self.findViews(of: WorkstreamTerminalView.self, in: host)
        #expect(remaining.count == 1)
        #expect(remaining[0] === viewA)
        #expect(socketA.acceptCount == 1)
    }

    private func waitForSingleVisibleView(
        in host: NSView,
        window: NSWindow,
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
        let visible = Self.findViews(of: WorkstreamTerminalView.self, in: host).filter { !$0.isHidden }
        return try #require(visible.first)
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
    @Published var showingWorkstream: Bool
    @Published var completedStreams: Set<String>

    init(entries: [DeckEntry], selectedStreamID: String, showingWorkstream: Bool, completedStreams: Set<String>) {
        self.entries = entries
        self.selectedStreamID = selectedStreamID
        self.showingWorkstream = showingWorkstream
        self.completedStreams = completedStreams
    }

    var liveIDs: Set<String> { Set(entries.filter(\.live).map(\.terminalID)) }

    var activeID: String? {
        guard showingWorkstream, !completedStreams.contains(selectedStreamID) else { return nil }
        return entries.first { $0.streamID == selectedStreamID && $0.live }?.terminalID
    }
}

@MainActor
private struct MountedDeckView: View {
    @ObservedObject var model: MountedDeckModel
    @State private var cache = MountedTerminals()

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
        let mounted = cache.idsToMount(liveIDs: model.liveIDs, activeID: model.activeID).compactMap { byID[$0] }
        let isDone = model.completedStreams.contains(model.selectedStreamID)
        ZStack {
            WorkstreamTerminalDeck(
                entries: mounted,
                appearance: "",
                activeStreamID: isDone ? nil : model.selectedStreamID,
                activeTerminalID: model.activeID,
                showingWorkstream: model.showingWorkstream,
                focusRequest: UUID(),
                refreshBeforeConnect: false,
                onDisconnect: { _ in },
                onRequestClose: { _ in }
            )
        }
        .frame(width: 480, height: 320)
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
