import Foundation
import Testing
@testable import Meridian

private func report(agent: SetupStatus, github: SetupStatus = .ok(""),
                    tools: SetupStatus = .ok(""), helpers: SetupStatus = .ok("")) -> SetupReport {
    SetupReport(items: [.commandLineTools: tools, .agent: agent, .github: github, .helpers: helpers])
}

@Suite(.serialized) struct SetupCheckTests {
    @Test func testParsesClaudeAuthStatus() {
        #expect(SetupCheck.parseClaudeAuth(#"{"loggedIn": true, "authMethod": "claude.ai"}"#))
        #expect(!SetupCheck.parseClaudeAuth(#"{"loggedIn": false}"#))
        #expect(!SetupCheck.parseClaudeAuth("Not logged in"))
        #expect(!SetupCheck.parseClaudeAuth(#"{"loggedIn": "yes"}"#))
    }

    @Test func testParsesCodexLoginStatus() {
        #expect(SetupCheck.parseCodexLogin("Logged in using ChatGPT", exitCode: 0))
        #expect(!SetupCheck.parseCodexLogin("Not logged in", exitCode: 1))
        #expect(!SetupCheck.parseCodexLogin("Logged in using ChatGPT", exitCode: 1))
    }

    @Test func testReadinessIgnoresGitHub() {
        #expect(report(agent: .ok(""), github: .missing("")).ready)
        #expect(report(agent: .ok(""), github: .signedOut("")).ready)
    }

    @Test func testSignedOutAgentDoesNotBlock() {
        #expect(report(agent: .signedOut("")).ready)
        #expect(!report(agent: .missing("")).ready)
        #expect(!report(agent: .ok(""), tools: .missing("")).ready)
        #expect(!report(agent: .ok(""), helpers: .missing("")).ready)
        #expect(!SetupReport(items: [:]).ready)
    }

    @Test func testAgentStatusPrefersAnySignedInAgent() {
        let claude = SetupAgent(cli: "claude", path: "/bin/claude", signedIn: false)
        let codex = SetupAgent(cli: "codex", path: "/bin/codex", signedIn: true)
        #expect(SetupCheck.agentStatus([claude, codex], hidden: nil).isOK)
        guard case .signedOut(let detail) = SetupCheck.agentStatus([claude], hidden: nil) else {
            Issue.record("A signed-out agent is a warning, not missing"); return
        }
        #expect(detail.contains("Claude Code"))
        guard case .missing(let hidden) = SetupCheck.agentStatus([], hidden: "/Users/me/.npm/bin/codex") else {
            Issue.record("An agent the bridge cannot see is missing"); return
        }
        #expect(hidden == "Found in /Users/me/.npm/bin, which Meridian can't see. Link it into ~/.local/bin.")
        #expect(SetupCheck.agentStatus([], hidden: nil) == .missing("Install Claude Code, Codex, or OpenCode 2."))
    }

    @Test func openCodeAlonePassesTheAgentCheck() {
        let agent = SetupAgent(cli: "opencode", path: "/bin/opencode", signedIn: false)
        #expect(report(agent: SetupCheck.agentStatus([agent], hidden: nil)).ready)
    }

    @Test func openCodeKeepsTheSignedOutWarning() {
        let agents = [SetupAgent(cli: "opencode", path: "/bin/opencode", signedIn: false),
                      SetupAgent(cli: "codex", path: "/bin/codex", signedIn: false)]
        #expect(SetupCheck.agentStatus(agents, hidden: nil).detail ==
                "Codex reports that it is signed out. Sign in, or continue if you use an API key.")
    }

    @Test func openCodeVersionGatesBothSetupPasses() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        let cli = folder.appendingPathComponent("opencode")
        for version in ["1.18.2", "opencode v2.5.1", "3.2.1", "2.5.1-beta.1", "invalid"] {
            try Data("#!/bin/sh\necho '\(version)'\n".utf8).write(to: cli)
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: cli.path)
            for signIn in [false, true] {
                let found = await SetupCheck.run(signIn: signIn, path: [folder.path])
                #expect(found.items[.agent]?.isOK == ["opencode v2.5.1", "2.5.1-beta.1"].contains(version))
            }
        }
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["MERIDIAN_OPENCODE_TESTS"] == "1"))
    func installedOpenCodeAlonePassesFromItsHomeBin() async throws {
        let fm = FileManager.default
        let home = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let bin = home.appendingPathComponent(".opencode/bin")
        try fm.createDirectory(at: bin, withIntermediateDirectories: true)
        defer { try? fm.removeItem(at: home) }
        let real = try #require(SetupCheck.locate("opencode", in: SetupCheck.bridgePath(ProcessInfo.processInfo.environment)))
        try fm.createSymbolicLink(atPath: bin.appendingPathComponent("opencode").path, withDestinationPath: real)
        // Stand-ins: an installed release may predate a helper, and only the agent is under test here.
        for helper in SetupCheck.helperNames {
            let stub = bin.appendingPathComponent(helper)
            try Data("#!/bin/sh\n".utf8).write(to: stub)
            try fm.setAttributes([.posixPermissions: 0o755], ofItemAtPath: stub.path)
        }
        let path = SetupCheck.bridgePath(["HOME": home.path]).filter { $0.hasPrefix(home.path) }
        let result = await SetupCheck.run(signIn: false, path: path)
        #expect(result.ready)
        #expect(result.agents.map(\.cli) == ["opencode"])
        print("OpenCode-only setup with ~/.opencode/bin linked to", real, "ready", result.ready)
    }

    @Test func testSearchPathMatchesTheBridge() {
        let path = SetupCheck.bridgePath(["PATH": "/usr/bin:/bin", "HOME": "/tmp/someone"])
        #expect(path == ["/usr/bin", "/bin", "/tmp/someone/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/tmp/someone/.opencode/bin"])
    }

    @MainActor @Test func testBridgeIsGatedUntilToolsExist() async {
        let previous = SetupCheck.toolsReady
        defer { SetupCheck.toolsReady = previous }
        SetupCheck.toolsReady = false
        await #expect(throws: SetupError.toolsMissing) { try await Bridge.run(["list"]) }
    }

    @MainActor @Test func testBridgeWaitsUntilSetupPasses() async {
        let previous = (SetupCheck.toolsReady, SetupCheck.passed)
        defer { (SetupCheck.toolsReady, SetupCheck.passed) = previous }
        SetupCheck.toolsReady = true
        SetupCheck.passed = false
        await #expect(throws: SetupError.setupIncomplete) { try await Bridge.run(["list"]) }
    }

    @MainActor @Test func testSheetOpensFromHelpAndContinueOpensTheGate() {
        let previous = SetupCheck.passed
        defer { SetupCheck.passed = previous }
        let model = SetupModel()
        model.show()
        #expect(model.presented && !model.passed && !SetupCheck.passed)
        model.finish()
        #expect(!model.presented && model.passed && SetupCheck.passed)
        // Opened again from Help after setup passed, Continue still just closes it.
        model.show()
        #expect(model.presented)
        model.finish()
        #expect(!model.presented && model.passed)
    }

    @MainActor @Test func testLaunchOpensTheGateBeforeSignInChecksFinish() async {
        let previous = SetupCheck.passed
        defer { SetupCheck.passed = previous }
        let (release, releaseSignIn) = AsyncStream<Void>.makeStream()
        let calls = Calls()
        let model = SetupModel { signIn in
            calls.all.append(signIn)
            guard signIn else { return report(agent: .ok("Claude Code found. Checking sign-in…")) }
            for await _ in release { break }  // Stands in for a slow `gh auth status`.
            return report(agent: .ok("Claude Code is signed in."), github: .signedOut(""))
        }
        let launch = Task { await model.launch() }
        for _ in 0..<200 where !model.passed { try? await Task.sleep(for: .milliseconds(10)) }
        #expect(model.passed && SetupCheck.passed && !model.presented)
        #expect(calls.all == [false, true])
        #expect(model.report?.items[.agent] == .ok("Claude Code found. Checking sign-in…"))
        releaseSignIn.yield()
        await launch.value
        #expect(model.report?.items[.agent] == .ok("Claude Code is signed in."))
        #expect(model.report?.items[.github] == .signedOut(""))
    }

    @MainActor @Test func testLaunchShowsTheSheetWhenLocalChecksFail() async {
        let previous = SetupCheck.passed
        defer { SetupCheck.passed = previous }
        let model = SetupModel { _ in report(agent: .missing("Install Claude Code, Codex, or OpenCode 2.")) }
        await model.launch()
        #expect(model.presented && !model.passed)
    }

    @Test func testLocalPassSpawnsOnlyLocalChecks() async throws {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("setup-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: folder) }
        // One agent on the PATH, no second agent and no GitHub CLI: the usual one-agent install.
        let claude = folder.appendingPathComponent("claude")
        try Data("#!/bin/sh\n".utf8).write(to: claude)
        try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: claude.path)
        let ran = Ran()
        let runner: SetupCheck.Runner = { executable, arguments, _ in
            await ran.add(([executable] + arguments).joined(separator: " "))
            return SetupCheck.Output(status: 0, stdout: "", stderr: "")
        }
        let local = await SetupCheck.run(signIn: false, path: [folder.path], runner: runner)
        #expect(local.items[.agent] == .ok("Claude Code found. Checking sign-in…"))
        #expect(await ran.all.sorted() == ["/usr/bin/git --version", "/usr/bin/python3 -c ", "/usr/bin/xcode-select -p"])
        _ = await SetupCheck.run(signIn: true, path: [folder.path], runner: runner)
        let full = await ran.all
        #expect(full.contains(claude.path + " auth status"))
        #expect(full.contains("/bin/zsh -lc command -v gh"))
        #expect(!full.contains("/bin/zsh -lc command -v codex"))  // An agent is on the PATH, so no probe for another.
    }

    @Test func testSignedOutWordingAgreesWithTheNumberOfAgents() {
        let claude = SetupAgent(cli: "claude", path: "/bin/claude", signedIn: false)
        let codex = SetupAgent(cli: "codex", path: "/bin/codex", signedIn: false)
        #expect(SetupCheck.agentStatus([claude, codex], hidden: nil).detail
                == "Claude Code and Codex report that they are signed out. Sign in, or continue if you use an API key.")
        #expect(SetupCheck.agentStatus([codex], hidden: nil).detail
                == "Codex reports that it is signed out. Sign in, or continue if you use an API key.")
    }

    @Test func testPythonNeverRunsWithoutCommandLineTools() async {
        let ran = Ran()
        let status = await SetupCheck.commandLineTools { executable, _ in
            await ran.add(executable)
            return SetupCheck.Output(status: executable == "/usr/bin/xcode-select" ? 2 : 0, stdout: "", stderr: "")
        }
        #expect(!status.isOK)
        #expect(await ran.all == ["/usr/bin/xcode-select"])
        let ready = await SetupCheck.commandLineTools { _, _ in SetupCheck.Output(status: 0, stdout: "", stderr: "") }
        #expect(ready.isOK)
    }
}

@MainActor private final class Calls {
    var all: [Bool] = []
}

private actor Ran {
    var all: [String] = []
    func add(_ executable: String) { all.append(executable) }
}
