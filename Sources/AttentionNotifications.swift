import AppKit
import UserNotifications
import SwiftUI
import OSLog

@MainActor
final class AttentionNotifications: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate, ObservableObject {
    static let linearReplyInterval = Duration.seconds(45)
    @Published var destination: String?
    var terminalDestination: String?
    let store = Store()
    let manager = ManagerStore()
    let workflow = WorkflowStore()
    let maintenance = BeadsMaintenance()
    /// The `watch` process: it pushes the sidebar and the Manager state, so the loop below reads them.
    lazy var feed = SnapshotFeed(store: store, manager: manager)
    let shadow = CoreShadow()
    /// No bridge call runs until setup passes for this launch.
    let setup = SetupModel()
    /// The workstream terminal on screen; sweeps never type into it while the app is active.
    var focusedTerminal: String? { didSet { reportFocus() } }
    private var reportedFocus: String?
    private var focusReport: Task<Void, Never>?
    private let center = UNUserNotificationCenter.current()
    private let defaultsKey = "presentedAttentionRequests"
    private let readyDefaultsKey = "presentedReadyMessages"
    private let log = Logger(subsystem: "local.meridian.app", category: "notifications")
    private var lastPipelinePoll = Date.distantPast
    private var pipelinePollRunning = false
    private var substreamTickRunning = false

    func applicationWillFinishLaunching(_ notification: Notification) {
        center.delegate = self
    }

    func applicationWillTerminate(_ notification: Notification) {
        // Closing its stdin ends watch; a crash closes it too.
        feed.stop()
        shadow.stop()
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        // Workstreams are persisted and their dtach processes outlive this UI.
        // Quitting is not a request to close any terminal sessions.
        .terminateNow
    }

    func applicationDidBecomeActive(_ notification: Notification) { reportActivity() }
    func applicationDidResignActive(_ notification: Notification) { reportActivity() }

    private func reportActivity() {
        guard setup.passed else { return }
        reportFocus()
        let active = NSApp.isActive ? "1" : "0"
        Task { _ = try? await Bridge.run(["manager-active", active]) }
    }

    /// A sweep consults for minutes, so the bridge re-reads this just before it types.
    private func reportFocus() {
        guard setup.passed else { return }
        let id = NSApp.isActive ? focusedTerminal ?? "" : ""
        guard id != reportedFocus else { return }
        reportedFocus = id
        // Reports run in order, so an older one never lands last.
        let previous = focusReport
        focusReport = Task {
            await previous?.value
            _ = try? await Bridge.run(["manager-focus", id])
        }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let caffeinate = Process()
        caffeinate.executableURL = URL(fileURLWithPath: "/usr/bin/caffeinate")
        // Watching Meridian's PID also releases the assertions after a force quit.
        caffeinate.arguments = ["-dimsu", "-w", String(ProcessInfo.processInfo.processIdentifier)]
        do {
            try caffeinate.run()
        } catch {
            log.error("Unable to launch caffeinate: \(error.localizedDescription)")
        }

        Task {
            do {
                _ = try await center.requestAuthorization(options: [.alert, .sound])
            } catch {
                log.error("Unable to request notification permission: \(error.localizedDescription)")
            }
        }
        Task {
            await setup.launch()
            await setup.waitUntilPassed()
            reportActivity()
            startPolling()
        }
    }

    private func startPolling() {
        feed.start()
        shadow.start()
        Task {
            while !Task.isCancelled {
                for stream in store.rows where stream.state != .done {
                    for thread in stream.linearQuestions ?? [] where thread.reply == nil || thread.pending {
                        let action = thread.reply == nil ? "linear-poll" : "linear-deliver"
                        do { _ = try await Bridge.run([action, stream.id, String(thread.ask)]) }
                        catch { log.error("Linear thread refresh failed: \(error.localizedDescription)") }
                    }
                }
                try? await Task.sleep(for: Self.linearReplyInterval)
            }
        }
        Task {
            while !Task.isCancelled {
                maintenance.tick()
                // While watch runs, the rows and the Manager state are its latest snapshot, and nothing starts here.
                await feed.refreshStreams()
                if store.loadError.isEmpty {
                    await update(store.rows)
                    pollPipelines()
                    tickSubstreams()
                }
                // The Workflow numbers read all of Beads, so they refresh beside the loop on their own cadence.
                Task { await workflow.tick() }
                // A sweep can take minutes, so it runs beside the loop rather than inside it.
                let refreshed = await feed.refreshManager()
                await notifyReady(manager.state?.messages ?? [], streams: store.rows)
                if refreshed {
                    let exclude = NSApp.isActive ? focusedTerminal : nil
                    for bot in manager.state?.bots ?? [] where manager.due(bot) {
                        Task { await manager.runBot(bot.id, excluding: exclude) }
                    }
                }
                try? await Task.sleep(nanoseconds: 3_000_000_000)
            }
        }
    }

    /// Asks the bridge to read the pull requests of runs that wait on GitHub, about once a minute.
    /// The poll runs on its own, so a slow `gh` never delays the refresh, and never overlaps the last one.
    private func pollPipelines() {
        let ids = store.rows.filter { $0.pipeline?.polling == true }.map(\.id)
        guard !ids.isEmpty, !pipelinePollRunning, Date().timeIntervalSince(lastPipelinePoll) >= 60 else { return }
        lastPipelinePoll = Date()
        pipelinePollRunning = true
        Task {
            defer { pipelinePollRunning = false }
            do {
                _ = try await Bridge.run(["pipeline-poll"] + ids)
            } catch {
                log.error("Unable to poll pull requests: \(error.localizedDescription)")
            }
        }
    }

    /// Delivers sub-workstream updates and polls their pull requests; the bridge throttles GitHub to once a minute.
    private func tickSubstreams() {
        guard !substreamTickRunning, store.rows.contains(where: { $0.parentStream != nil }) else { return }
        substreamTickRunning = true
        Task {
            defer { substreamTickRunning = false }
            do {
                _ = try await Bridge.run(["substream-tick"])
            } catch {
                log.error("Unable to update sub-workstreams: \(error.localizedDescription)")
            }
        }
    }

    private func update(_ streams: [Stream]) async {
        var presented = Set(UserDefaults.standard.stringArray(forKey: defaultsKey) ?? [])
        var requests: [String: (Stream, String, String)] = [:]
        for stream in streams where stream.state != .done && stream.live {
            for terminal in stream.terminals where terminal.live {
                if terminal.state == .needsYou {
                    requests[terminal.id] = (stream, terminal.title + ": " + terminal.detail, terminal.id)
                }
                for agent in terminal.agents where agent.state == .needsYou {
                    requests[terminal.id + "/" + agent.id] = (stream, agent.title + " needs your attention.", terminal.id)
                }
            }
        }
        let cleared = presented.subtracting(requests.keys)
        if !cleared.isEmpty {
            center.removePendingNotificationRequests(withIdentifiers: Array(cleared))
            center.removeDeliveredNotifications(withIdentifiers: Array(cleared))
            presented.subtract(cleared)
        }
        let new = Set(requests.keys).subtracting(presented)
        if !new.isEmpty, await center.notificationSettings().authorizationStatus == .authorized {
            for id in new.sorted() {
                guard let (stream, reason, terminalID) = requests[id] else { continue }
                let content = UNMutableNotificationContent()
                content.title = stream.title
                content.subtitle = stream.terminals.contains { $0.id == id && $0.failed == true } ? "Agent error" : "Needs you"
                content.body = reason
                content.threadIdentifier = stream.id
                content.userInfo = ["stream": stream.id, "terminal": terminalID]
                content.sound = .default
                do {
                    try await center.add(UNNotificationRequest(identifier: id, content: content, trigger: nil))
                    presented.insert(id)
                } catch {
                    log.error("Unable to deliver attention alert: \(error.localizedDescription)")
                }
            }
        }
        let saved = presented.sorted()
        if saved != (UserDefaults.standard.stringArray(forKey: defaultsKey) ?? []) {
            UserDefaults.standard.set(saved, forKey: defaultsKey)
        }
    }

    /// Posts one notification per pull request head of each "ready to merge" card, keyed ready/<id>/<head>
    /// (ready/<id>/<revision> only when the card names no head). A new push notifies again; a text refresh or a new
    /// revision on the same head, and a restart, do not.
    func notifyReady(_ messages: [ManagerMessage], streams: [Stream]) async {
        var presented = UserDefaults.standard.stringArray(forKey: readyDefaultsKey) ?? []
        let ready = messages.filter { $0.kind == "ready" && !presented.contains($0.readyNotificationID) }
        guard !ready.isEmpty, await center.notificationSettings().authorizationStatus == .authorized else { return }
        for message in ready {
            guard let stream = streams.first(where: { $0.id == message.stream }) else { continue }
            let id = message.readyNotificationID
            let content = UNMutableNotificationContent()
            content.title = stream.title
            content.subtitle = "Ready to merge"
            content.body = message.text
            content.threadIdentifier = stream.id
            content.userInfo = ["stream": stream.id]
            content.sound = .default
            do {
                try await center.add(UNNotificationRequest(identifier: id, content: content, trigger: nil))
                presented.append(id)
            } catch {
                log.error("Unable to deliver ready-to-merge alert: \(error.localizedDescription)")
            }
        }
        let saved = Self.trimmedReadyKeys(presented, visible: messages)
        if saved != (UserDefaults.standard.stringArray(forKey: readyDefaultsKey) ?? []) {
            UserDefaults.standard.set(saved, forKey: readyDefaultsKey)
        }
    }

    /// The newest `limit` presented keys, always keeping those of ready cards still on screen, so a card that
    /// stays up while newer cards notify is never notified again.
    nonisolated static func trimmedReadyKeys(_ presented: [String], visible: [ManagerMessage],
                                             limit: Int = 200) -> [String] {
        let active = Set(visible.filter { $0.kind == "ready" }.map(\.readyNotificationID))
        let kept = presented.filter { active.contains($0) }
        let rest = presented.filter { !active.contains($0) }
        return Array(rest.suffix(max(0, limit - kept.count))) + kept
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
        willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        [.banner, .list, .sound]
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter,
        didReceive response: UNNotificationResponse) async {
        guard response.actionIdentifier == UNNotificationDefaultActionIdentifier,
              let id = response.notification.request.content.userInfo["stream"] as? String else { return }
        await MainActor.run {
            terminalDestination = response.notification.request.content.userInfo["terminal"] as? String
            destination = id
            NSApp.activate(ignoringOtherApps: true)
        }
    }
}

/// Asks the bridge to keep the Beads store small, once after launch and then every 30 minutes. A run takes seconds
/// to minutes, so it goes on beside the refresh loop and never overlaps the last one.
@MainActor
final class BeadsMaintenance: ObservableObject {
    static let interval: TimeInterval = 30 * 60
    /// Why the store could not be kept small. It stays until a run succeeds or finds nothing to do.
    @Published private(set) var error = ""
    private var lastRun = Date.distantPast
    private var running = false
    private let run: ([String]) async throws -> Data
    private struct Outcome: Decodable { let status, reason: String }

    init(run: @escaping ([String]) async throws -> Data = { try await Bridge.run($0) }) {
        self.run = run
    }

    func tick(now: Date = Date()) {
        guard !running, now.timeIntervalSince(lastRun) >= Self.interval else { return }
        lastRun = now
        running = true
        Task {
            defer { running = false }
            do {
                let outcome = try JSONDecoder().decode(Outcome.self, from: try await run(["beads-maintain"]))
                error = outcome.status == "failed" ? outcome.reason : ""
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}

/// Shows beside the list's load error: each refresh clears that one, and it holds back notifications.
struct BeadsMaintenanceNotice: View {
    @ObservedObject var maintenance: BeadsMaintenance

    var body: some View {
        if !maintenance.error.isEmpty {
            Text(maintenance.error).foregroundStyle(.red).textSelection(.enabled).padding(8)
        }
    }
}
