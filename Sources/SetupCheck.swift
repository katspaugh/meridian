import Foundation

enum SetupItem: String, CaseIterable {
    case commandLineTools, agent, github, helpers
}

/// Each case carries the row's detail text.
enum SetupStatus: Equatable {
    case ok(String), missing(String), signedOut(String)

    var detail: String {
        switch self {
        case .ok(let text), .missing(let text), .signedOut(let text): return text
        }
    }

    var isOK: Bool { if case .ok = self { true } else { false } }
}

/// A coding agent CLI found on the bridge's `PATH`.
struct SetupAgent: Equatable {
    let cli, path: String
    let signedIn: Bool
    var name: String { SetupCheck.agentNames[cli] ?? cli }
}

struct SetupReport {
    var items: [SetupItem: SetupStatus]
    /// Agent CLIs on the bridge's `PATH`, Claude Code first.
    var agents: [SetupAgent] = []
    /// A CLI that only the login shell finds, which the bridge cannot run.
    var hiddenAgent: String? = nil
    var githubPath: String? = nil

    /// Sign-in never blocks: API-key, Bedrock and Vertex users can report signed out and still work.
    var ready: Bool {
        guard items[.commandLineTools]?.isOK == true, items[.helpers]?.isOK == true else { return false }
        switch items[.agent] {
        case .ok, .signedOut: return true
        case .missing, nil: return false
        }
    }
}

enum SetupError: LocalizedError, Equatable {
    case toolsMissing, setupIncomplete

    var errorDescription: String? {
        switch self {
        case .toolsMissing: return "Install Command Line Tools to continue."
        case .setupIncomplete: return "Finish setting up Meridian to continue."
        }
    }
}

enum SetupCheck {
    static let agentNames = ["claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode"]
    static let helperNames = ["bd", "dtach", "meridian-host"]

    /// The last known Command Line Tools result. The bridge runs `/usr/bin/python3`, which is a stub
    /// that opens a system install dialog until the tools exist, so nothing spawns it before this is true.
    @MainActor static var toolsReady = false
    /// True once setup passed for this launch. Until then no bridge call runs, even with the tools present.
    @MainActor static var passed = false

    static func parseClaudeAuth(_ output: String) -> Bool {
        guard let object = try? JSONSerialization.jsonObject(with: Data(output.utf8)) as? [String: Any] else { return false }
        return object["loggedIn"] as? Bool == true
    }

    static func parseCodexLogin(_ output: String, exitCode: Int32) -> Bool {
        exitCode == 0 && output.contains("Logged in")
    }

    /// The bridge's `PATH`: the app's own, then the folders `streams.py` appends. Like Python's
    /// `Path.home()`, `~` comes from `HOME`.
    static func bridgePath(_ environment: [String: String]) -> [String] {
        let home = environment["HOME"] ?? NSHomeDirectory()
        let own = (environment["PATH"] ?? "").split(separator: ":").map(String.init)
        return own + [home + "/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", home + "/.opencode/bin"]
    }

    static func agentStatus(_ agents: [SetupAgent], hidden: String?) -> SetupStatus {
        func names(_ agents: [SetupAgent]) -> String { agents.map(\.name).joined(separator: " and ") }
        let signedIn = agents.filter(\.signedIn)
        if !signedIn.isEmpty {
            return .ok(names(signedIn) + (signedIn.count == 1 ? " is" : " are") + " signed in.")
        }
        let accounts = agents.filter { $0.cli != "opencode" }
        if !accounts.isEmpty {
            let verb = accounts.count == 1 ? " reports that it is signed out." : " report that they are signed out."
            return .signedOut(names(accounts) + verb + " Sign in, or continue if you use an API key.")
        }
        if !agents.isEmpty {
            return .ok("OpenCode 2 is installed. Choose a model in its terminal.")
        }
        if let hidden { return .missing(hiddenMessage(hidden)) }
        return .missing("Install Claude Code, Codex, or OpenCode 2.")
    }

    static func hiddenMessage(_ path: String) -> String {
        "Found in \((path as NSString).deletingLastPathComponent), which Meridian can't see. Link it into ~/.local/bin."
    }

    /// Without signIn, only local checks run: Command Line Tools, the bundled helpers, and which CLIs are on
    /// the `PATH`. They decide whether Meridian can start, so launch waits for them alone. Sign-in and GitHub
    /// status, which may contact a server, fill in with a full run afterwards.
    typealias Runner = @Sendable (_ executable: String, _ arguments: [String], _ environment: [String: String]?) async -> Output?

    static func run(signIn: Bool = true, path: [String]? = nil,
                    runner: @escaping Runner = { await execute($0, $1, environment: $2) }) async -> SetupReport {
        let tools = await commandLineTools { await runner($0, $1, nil) }
        await MainActor.run { toolsReady = tools.isOK }
        let path = path ?? bridgePath(ProcessInfo.processInfo.environment)
        let environment = ProcessInfo.processInfo.environment.merging(["PATH": path.joined(separator: ":")]) { _, new in new }
        // The login shell probe takes up to its timeout, so it runs only when its answer is shown:
        // for agents when none is on the PATH, and for GitHub in the full run.
        let probeAgents = !["claude", "codex", "opencode"].contains { locate($0, in: path) != nil }
        async let claude = agent("claude", path: path, environment: environment, signIn: signIn, probe: probeAgents, runner: runner)
        async let codex = agent("codex", path: path, environment: environment, signIn: signIn, probe: probeAgents, runner: runner)
        async let openCode = agent("opencode", path: path, environment: environment, signIn: signIn, probe: probeAgents, runner: runner)
        async let github = github(path: path, environment: environment, signIn: signIn, runner: runner)
        let found = await [claude, codex, openCode]
        let agents = found.compactMap(\.agent)
        let hidden = agents.isEmpty ? found.compactMap(\.hidden).first : nil
        let (githubStatus, githubPath) = await github
        let agentItem: SetupStatus
        if agents.isEmpty, locate("opencode", in: path) != nil {
            agentItem = .missing("Meridian needs OpenCode 2. Check your installation or update the CLI.")
        } else if signIn || agents.allSatisfy({ $0.cli == "opencode" }) {
            agentItem = agentStatus(agents, hidden: hidden)
        } else {
            agentItem = .ok(agents.map(\.name).joined(separator: " and ") + " found. Checking sign-in…")
        }
        return SetupReport(items: [
            .commandLineTools: tools,
            .agent: agentItem,
            .github: githubStatus,
            .helpers: helpers(path: path)
        ], agents: agents, hiddenAgent: hidden, githubPath: githubPath)
    }

    static func commandLineTools(
        run: (String, [String]) async -> Output? = { await execute($0, $1) }
    ) async -> SetupStatus {
        let missing = SetupStatus.missing("Meridian needs Apple's Command Line Tools for Python and Git.")
        // Without the tools, /usr/bin/python3 opens an install dialog, so it only runs once xcode-select finds them.
        guard await run("/usr/bin/xcode-select", ["-p"])?.status == 0 else { return missing }
        for (tool, arguments) in [("/usr/bin/python3", ["-c", ""]), ("/usr/bin/git", ["--version"])] {
            guard await run(tool, arguments)?.status == 0 else { return missing }
        }
        return .ok("Python and Git are installed.")
    }

    private static func agent(_ cli: String, path: [String], environment: [String: String], signIn: Bool,
                              probe: Bool, runner: Runner) async -> (agent: SetupAgent?, hidden: String?) {
        guard let executable = locate(cli, in: path) else {
            return (nil, probe ? await loginShellPath(cli, runner: runner) : nil)
        }
        let signedIn: Bool
        if cli == "opencode" {
            // Match the bridge's launch check, including the local pass that opens the setup gate.
            let pattern = #"^(?:opencode\s+)?v?2\.\d+\.\d+(?:[-+]\S+)?$"#
            guard let output = await runner(executable, ["--version"], environment), output.status == 0,
                  output.stdout.trimmingCharacters(in: .whitespacesAndNewlines)
                    .range(of: pattern, options: [.regularExpression, .caseInsensitive]) != nil else {
                return (nil, nil)
            }
            signedIn = false
        } else if !signIn {
            signedIn = false
        } else if cli == "claude" {
            let output = await runner(executable, ["auth", "status"], environment)
            signedIn = output.map { $0.status == 0 && parseClaudeAuth($0.stdout) } ?? false
        } else {
            // `codex login status` writes its result to stderr.
            let output = await runner(executable, ["login", "status"], environment)
            signedIn = output.map { parseCodexLogin($0.stdout + $0.stderr, exitCode: $0.status) } ?? false
        }
        return (SetupAgent(cli: cli, path: executable, signedIn: signedIn), nil)
    }

    private static func github(path: [String], environment: [String: String], signIn: Bool,
                               runner: Runner) async -> (SetupStatus, String?) {
        guard let executable = locate("gh", in: path) else {
            if signIn, let hidden = await loginShellPath("gh", runner: runner) { return (.missing(hiddenMessage(hidden)), nil) }
            return (.missing("Needed for pull request features."), nil)
        }
        // `gh auth status` contacts GitHub, so the launch check leaves it to the full run.
        guard signIn else { return (.ok("Checking sign-in…"), executable) }
        let output = await runner(executable, ["auth", "status"], environment)
        if output?.status == 0 { return (.ok("Signed in."), executable) }
        return (.signedOut("Sign in to use pull request features."), executable)
    }

    /// Mirrors the bridge: a bundle with a Helpers folder must carry both helpers there; a build without
    /// one, such as `swift run`, uses whatever the bridge's `PATH` finds.
    private static func helpers(path: [String]) -> SetupStatus {
        let folder = Bundle.main.bundleURL.appendingPathComponent("Contents/Helpers")
        var isDirectory: ObjCBool = false
        let bundled = FileManager.default.fileExists(atPath: folder.path, isDirectory: &isDirectory) && isDirectory.boolValue
        let found = helperNames.allSatisfy { name in
            bundled ? FileManager.default.isExecutableFile(atPath: folder.appendingPathComponent(name).path)
                    : locate(name, in: path) != nil
        }
        return found ? .ok("Included with Meridian.") : .missing("Meridian's bundled tools are missing. Reinstall Meridian.")
    }

    static func locate(_ name: String, in path: [String]) -> String? {
        path.lazy.map { ($0 as NSString).appendingPathComponent(name) }
            .first { FileManager.default.isExecutableFile(atPath: $0) }
    }

    private static func loginShellPath(_ cli: String, runner: Runner) async -> String? {
        guard let output = await runner("/bin/zsh", ["-lc", "command -v " + cli], nil), output.status == 0 else { return nil }
        let found = output.stdout.trimmingCharacters(in: .whitespacesAndNewlines)
        return found.hasPrefix("/") && !found.contains("\n") ? found : nil
    }

    struct Output {
        let status: Int32
        let stdout, stderr: String
    }

    /// Runs a check and gives up after `timeout` seconds. A check that does not finish returns nil.
    static func execute(_ executable: String, _ arguments: [String], environment: [String: String]? = nil,
                        timeout: TimeInterval = 10) async -> Output? {
        await withCheckedContinuation { continuation in
            let once = Once(continuation)
            let process = Process(), output = Pipe(), errors = Pipe()
            process.executableURL = URL(fileURLWithPath: executable)
            process.arguments = arguments
            if let environment { process.environment = environment }
            process.standardInput = FileHandle.nullDevice
            process.standardOutput = output
            process.standardError = errors
            do { try process.run() } catch { once.resume(nil); return }
            // A child that keeps the pipes open would hold the reads, so the deadline resumes on its own.
            DispatchQueue.global().asyncAfter(deadline: .now() + timeout) {
                if process.isRunning { process.terminate() }
            }
            DispatchQueue.global().asyncAfter(deadline: .now() + timeout + 1) { once.resume(nil) }
            DispatchQueue.global(qos: .userInitiated).async {
                let group = DispatchGroup()
                let stderr = Box()
                group.enter()
                DispatchQueue.global(qos: .userInitiated).async {
                    stderr.data = errors.fileHandleForReading.readDataToEndOfFile()
                    group.leave()
                }
                let stdout = output.fileHandleForReading.readDataToEndOfFile()
                group.wait()
                process.waitUntilExit()
                let timedOut = process.terminationReason == .uncaughtSignal
                once.resume(timedOut ? nil : Output(status: process.terminationStatus,
                                                    stdout: String(decoding: stdout, as: UTF8.self),
                                                    stderr: String(decoding: stderr.data, as: UTF8.self)))
            }
        }
    }

    private final class Box: @unchecked Sendable { var data = Data() }

    private final class Once: @unchecked Sendable {
        private let lock = NSLock()
        private var continuation: CheckedContinuation<Output?, Never>?
        init(_ continuation: CheckedContinuation<Output?, Never>) { self.continuation = continuation }
        func resume(_ value: Output?) {
            lock.lock()
            let pending = continuation
            continuation = nil
            lock.unlock()
            pending?.resume(returning: value)
        }
    }
}
