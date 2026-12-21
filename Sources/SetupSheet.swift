import SwiftUI
import AppKit

/// Holds the latest setup report and whether the app may start its bridge calls for this launch.
@MainActor final class SetupModel: ObservableObject {
    @Published private(set) var report: SetupReport?
    @Published var presented = false
    /// True once every required item passed at launch, or the user chose Continue.
    @Published private(set) var passed = false {
        didSet { SetupCheck.passed = passed }
    }
    private var checking = false
    private let check: @MainActor (_ signIn: Bool) async -> SetupReport

    init(check: @escaping @MainActor (_ signIn: Bool) async -> SetupReport = { await SetupCheck.run(signIn: $0) }) {
        self.check = check
    }

    /// The sheet appears on its own only when a required item is missing. The gate opens on the local
    /// checks, so a slow sign-in or GitHub check never holds the window; those fill in afterwards.
    func launch() async {
        let local = await check(false)
        if report == nil { report = local }
        if local.ready { passed = true } else { presented = true }
        await recheck()
    }

    func recheck() async {
        guard !checking else { return }
        checking = true
        defer { checking = false }
        report = await check(true)
    }

    func show() { presented = true }

    func finish() {
        passed = true
        presented = false
    }

    func waitUntilPassed() async {
        for await value in $passed.values where value { return }
    }
}

/// Shows the main window only after setup passes, so nothing behind the sheet calls the bridge.
struct SetupGate<Content: View>: View {
    @ObservedObject var setup: SetupModel
    @ViewBuilder var content: () -> Content

    var body: some View {
        Group {
            if setup.passed {
                content()
            } else {
                Group {
                    if setup.report == nil { ProgressView("Checking setup…") } else { Color.clear }
                }
                .frame(minWidth: 720, maxWidth: .infinity, minHeight: 440, maxHeight: .infinity)
            }
        }
        .sheet(isPresented: $setup.presented) { SetupSheet(model: setup) }
    }
}

/// Settings call the bridge, so they wait for setup like the main window does.
struct SetupRequired<Content: View>: View {
    @ObservedObject var setup: SetupModel
    @ViewBuilder var content: () -> Content
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        if setup.passed {
            content()
        } else {
            VStack(spacing: 12) {
                Text("Finish setting up Meridian to change its settings.").foregroundStyle(.secondary)
                Button("Open Setup…") {
                    openWindow(id: "dashboard")
                    setup.show()
                }
            }
            .padding(40)
        }
    }
}

struct SetupSheet: View {
    @ObservedObject var model: SetupModel
    @State private var copied: SetupItem?

    static let claudeInstall = "curl -fsSL https://claude.ai/install.sh | bash"
    static let meridianInstall = "curl -fsSL https://raw.githubusercontent.com/katspaugh/meridian/main/install.sh | sh"
    static let codexInstructions = URL(string: "https://developers.openai.com/codex/cli/")!
    static let githubInstructions = URL(string: "https://cli.github.com")!

    private var items: [SetupItem] {
        // Bundled tools have no row unless they are missing.
        SetupItem.allCases.filter { $0 != .helpers || model.report?.items[.helpers]?.isOK == false }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 6) {
                Text("Set Up Meridian").font(.title2.weight(.semibold))
                Text("Meridian needs a few things on this Mac before it can run workstreams.")
                    .foregroundStyle(.secondary)
            }
            if let report = model.report {
                VStack(spacing: 0) {
                    ForEach(Array(items.enumerated()), id: \.element) { index, item in
                        if index > 0 { Divider() }
                        row(item, report: report)
                    }
                }
                .card()
            } else {
                ProgressView("Checking…").frame(maxWidth: .infinity, minHeight: 120)
            }
            HStack {
                Text("Meridian checks again every few seconds.")
                    .font(.callout).foregroundStyle(.secondary)
                Spacer()
                Button("Continue") { model.finish() }
                    .keyboardShortcut(.defaultAction)
                    .disabled(model.report?.ready != true && !model.passed)
            }
        }
        .padding(24)
        .frame(width: 560)
        .interactiveDismissDisabled(!model.passed)
        .task {
            while !Task.isCancelled {
                await model.recheck()
                do { try await Task.sleep(for: .seconds(3)) } catch { return }
            }
        }
    }

    private func title(_ item: SetupItem) -> String {
        switch item {
        case .commandLineTools: return "Command Line Tools"
        case .agent: return "A coding agent"
        case .github: return "GitHub CLI"
        case .helpers: return "Meridian's bundled tools"
        }
    }

    private func row(_ item: SetupItem, report: SetupReport) -> some View {
        let status = report.items[item] ?? .missing("")
        let optional = item == .github
        return HStack(alignment: .top, spacing: 12) {
            icon(status, optional: optional)
                .font(.system(size: 17))
                .frame(width: 20)
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 6) {
                    Text(title(item)).fontWeight(.medium)
                    if optional {
                        Text("Optional")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1)
                            .background(Capsule().fill(.quaternary))
                    }
                }
                Text(status.detail)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 12)
            action(item, status: status, report: report)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 12)
        .accessibilityElement(children: .contain)
    }

    @ViewBuilder private func icon(_ status: SetupStatus, optional: Bool) -> some View {
        switch status {
        case .ok:
            Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityLabel("Ready")
        case .signedOut:
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange).accessibilityLabel("Signed out")
        case .missing where optional:
            Image(systemName: "minus.circle").foregroundStyle(.secondary).accessibilityLabel("Not installed")
        case .missing:
            Image(systemName: "xmark.circle.fill").foregroundStyle(.red).accessibilityLabel("Missing")
        }
    }

    @ViewBuilder private func action(_ item: SetupItem, status: SetupStatus, report: SetupReport) -> some View {
        switch (item, status) {
        case (_, .ok):
            EmptyView()
        case (.commandLineTools, _):
            Button("Install") { Self.run("/usr/bin/xcode-select", ["--install"]) }
        case (.agent, .signedOut):
            let agents = report.agents.filter { !$0.signedIn && $0.cli != "opencode" }
            if agents.count == 1, let agent = agents.first {
                Button("Sign in") { Self.signIn(agent) }
            } else {
                Menu("Sign in") {
                    ForEach(agents, id: \.cli) { agent in Button(agent.name) { Self.signIn(agent) } }
                }
                .fixedSize()
            }
        case (.agent, _):
            VStack(alignment: .trailing, spacing: 4) {
                if let hidden = report.hiddenAgent {
                    copyButton("Copy link command", item: item,
                               text: "mkdir -p ~/.local/bin && ln -s \(Self.quote(hidden)) ~/.local/bin/")
                } else {
                    copyButton("Copy install command", item: item, text: Self.claudeInstall)
                        .help("Copies the Claude Code install command. Paste it into Terminal.")
                    Link("Install Codex", destination: Self.codexInstructions).font(.callout)
                    Link("Install OpenCode", destination: URL(string: "https://opencode.ai/docs/")!).font(.callout)
                }
            }
        case (.github, .signedOut):
            if let gh = report.githubPath { Button("Sign in") { Self.openTerminal([gh, "auth", "login"]) } }
        case (.github, _):
            Link("Install instructions", destination: Self.githubInstructions)
        case (.helpers, _):
            copyButton("Copy install command", item: item, text: Self.meridianInstall)
                .help("Copies the command that reinstalls Meridian. Paste it into Terminal.")
        }
    }

    private func copyButton(_ label: String, item: SetupItem, text: String) -> some View {
        Button(copied == item ? "Copied" : label) {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
            copied = item
            Task {
                try? await Task.sleep(for: .seconds(2))
                if copied == item { copied = nil }
            }
        }
    }

    private static func signIn(_ agent: SetupAgent) {
        openTerminal(agent.cli == "codex" ? [agent.path, "login"] : [agent.path])
    }

    static func quote(_ value: String) -> String {
        "'" + value.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    /// Opens macOS Terminal on a one-off script, with the same `PATH` the bridge searches.
    static func openTerminal(_ arguments: [String]) {
        let path = SetupCheck.bridgePath(ProcessInfo.processInfo.environment).joined(separator: ":")
        let script = FileManager.default.temporaryDirectory
            .appendingPathComponent("meridian-sign-in-\(UUID().uuidString).command")
        let text = "#!/bin/sh\nrm -f \"$0\"\nexport PATH=\(quote(path))\nexec \(arguments.map(quote).joined(separator: " "))\n"
        do {
            try Data(text.utf8).write(to: script, options: .atomic)
            try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: script.path)
        } catch { return }
        run("/usr/bin/open", [script.path])
    }

    private static func run(_ executable: String, _ arguments: [String]) {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        try? process.run()
    }
}
