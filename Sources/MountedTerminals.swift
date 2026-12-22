import Foundation
import SwiftUI

/// Tracks which live terminal surfaces stay mounted in memory across workstream and pane switches.
///
/// Keeping recently visited terminals mounted (hidden with `isSurfaceVisible = false`) avoids
/// tearing down their Ghostty surfaces and reattaching to `dtach`, which only streams new output
/// and leaves freshly attached surfaces blank or partially repainted.
///
/// `mounted` preserves insertion order so SwiftUI `ForEach` does not shuffle `NSView` subviews in
/// the `ZStack`, while `recent` tracks LRU order for eviction once the cache exceeds `limit`.
struct MountedTerminals: Equatable {
    let limit: Int
    private(set) var mounted: [String] = []
    private var recent: [String] = []

    init(limit: Int = 24) {
        self.limit = max(1, limit)
    }

    var isEmpty: Bool { mounted.isEmpty }

    func contains(_ id: String) -> Bool { mounted.contains(id) }

    /// Records `preferredIDs` (such as live sibling tabs of the active stream) and `activeID` when live,
    /// prunes any ID that is no longer live, and evicts the least-recently-used non-protected terminal
    /// if the cache exceeds `limit`.
    mutating func reconcile(liveIDs: Set<String>, preferredIDs: [String] = [], activeID: String?) {
        mounted.removeAll { !liveIDs.contains($0) }
        recent.removeAll { !liveIDs.contains($0) }

        var toMount: [String] = []
        for id in preferredIDs where liveIDs.contains(id) && !toMount.contains(id) {
            toMount.append(id)
        }
        if let activeID, liveIDs.contains(activeID), !toMount.contains(activeID) {
            toMount.append(activeID)
        }

        for id in toMount {
            if !mounted.contains(id) {
                mounted.append(id)
            }
            if id != activeID, !recent.contains(id) {
                // Pre-mounted siblings that haven't been visited yet sit at the oldest end of `recent`
                // so they are evicted before previously visited terminals, and selecting another tab
                // never promotes an unvisited sibling ahead of a visited one.
                recent.insert(id, at: 0)
            }
        }
        if let activeID, liveIDs.contains(activeID) {
            recent.removeAll { $0 == activeID }
            recent.append(activeID)
        }

        let protected = Set(toMount)
        while mounted.count > limit {
            let candidate = recent.first(where: { !protected.contains($0) })
                ?? recent.first(where: { $0 != activeID })
                ?? recent.first
            guard let candidate else { break }
            mounted.removeAll { $0 == candidate }
            recent.removeAll { $0 == candidate }
        }
    }

    /// Drops an ID immediately (for example, when the user closes a terminal or a hidden transport drops).
    mutating func evict(_ id: String) {
        mounted.removeAll { $0 == id }
        recent.removeAll { $0 == id }
    }

    /// Stable IDs to render right now, including newly selected live IDs before `.onChange` persists them.
    func idsToMount(liveIDs: Set<String>, preferredIDs: [String] = [], activeID: String?) -> [String] {
        var ids = mounted.filter { liveIDs.contains($0) }
        for id in preferredIDs where liveIDs.contains(id) && !ids.contains(id) {
            ids.append(id)
        }
        if let activeID, liveIDs.contains(activeID), !ids.contains(activeID) {
            ids.append(activeID)
        }
        return ids
    }
}

/// A live workstream terminal paired with its owning stream ID, ordered stably for SwiftUI `ForEach`.
struct MountedWorkstreamTerminal: Identifiable {
    let streamID: String
    let terminal: WorkstreamTerminal
    var id: String { terminal.id }
}

extension MountedTerminals {
    func workstreamTerminals(
        from streams: [Stream],
        preferredIDs: [String] = [],
        activeID: String?
    ) -> [MountedWorkstreamTerminal] {
        var byID: [String: MountedWorkstreamTerminal] = [:]
        for stream in streams {
            for terminal in stream.terminals where terminal.live {
                byID[terminal.id] = MountedWorkstreamTerminal(streamID: stream.id, terminal: terminal)
            }
        }
        return idsToMount(liveIDs: Set(byID.keys), preferredIDs: preferredIDs, activeID: activeID)
            .compactMap { byID[$0] }
    }

    func bots(from bots: [SoulBot], activeID: String?) -> [SoulBot] {
        var byID: [String: SoulBot] = [:]
        for bot in bots where bot.id != "reviewer" && (bot.hasWorker || bot.enabled) {
            byID[bot.id] = bot
        }
        return idsToMount(liveIDs: Set(byID.keys), activeID: activeID).compactMap { byID[$0] }
    }
}

/// Hosts all currently mounted live workstream terminals in stable order, hiding inactive surfaces
/// with `isSurfaceVisible = false` instead of tearing them down on stream or pane switches.
@MainActor
struct WorkstreamTerminalDeck: View {
    let entries: [MountedWorkstreamTerminal]
    let appearance: String
    let activeStreamID: String?
    let activeTerminalID: String?
    let showingWorkstream: Bool
    let focusRequest: UUID
    var refreshBeforeConnect = true
    let onDisconnect: (WorkstreamTerminal) -> Void
    let onRequestClose: (MountedWorkstreamTerminal) -> Void

    var body: some View {
        ForEach(entries) { entry in
            let visible = showingWorkstream
                && entry.streamID == activeStreamID
                && entry.terminal.id == activeTerminalID
            StreamTerminal(streamID: entry.terminal.id, appearance: appearance,
                           focusRequest: visible ? focusRequest : nil,
                           socket: entry.terminal.terminalSocket,
                           isCodex: entry.terminal.provider == "codex",
                           visible: visible,
                           onDisconnect: { onDisconnect(entry.terminal) },
                           onRequestClose: { onRequestClose(entry) },
                           sessionIdentity: entry.terminal.session ?? entry.terminal.provider,
                           refreshBeforeConnect: refreshBeforeConnect)
                .id(entry.id)
                .opacity(visible ? 1 : 0)
                .allowsHitTesting(visible)
                .accessibilityHidden(!visible)
                .zIndex(visible ? 1 : 0)
        }
    }
}
