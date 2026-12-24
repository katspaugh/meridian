import AppKit
import Darwin
import Foundation
import SwiftUI
import Testing
@testable import GhosttyTerminal
@testable import Meridian

@Suite("SessionConnection", .serialized) struct SessionConnectionTests {
    private static let seed = "\u{1b}[?1000h\u{1b}[?1006h"
    private static let size = InMemoryTerminalViewport(columns: 80, rows: 24, widthPixels: 640, heightPixels: 384)

    @Test func hostGetsOneTrueSizeAndNoRedrawTrick() async throws {
        let host = try FakeSessionServer(onHello: { $0.write("meridian-host 1\n") },
                                         onSize: { $0.write("the screen") })
        defer { host.close() }
        let output = OutputBox()
        let connection = SessionConnection(path: host.path, streamID: "test-host", helloTimeout: .seconds(5),
                                           onDisconnect: {})
        connection.connect(restoreCodexMouseReporting: true, output: output.append)
        connection.resize(Self.size)

        #expect(await waitUntil { output.text.contains("the screen") })
        // The dtach path would follow with a second redraw 150 ms later.
        try await Task.sleep(for: .milliseconds(400))
        let packets = host.packets
        #expect(packets.map(\.type) == [16, 1, 3])
        let sizes = packets.filter { $0.type == 3 || $0.type == 4 }
        #expect(sizes.count == 1)
        #expect(sizes.first?.columns == 80)
        #expect(sizes.first?.rows == 24)
        #expect(output.text == "the screen")
    }

    @Test func hostGetsTheSizeThatComesAfterTheAnswer() async throws {
        let host = try FakeSessionServer(onHello: { $0.write("meridian-host 1\n") })
        defer { host.close() }
        let connection = SessionConnection(path: host.path, streamID: "test-host", helloTimeout: .seconds(5),
                                           onDisconnect: {})
        connection.connect(restoreCodexMouseReporting: false, output: { _ in })
        #expect(await waitUntil { host.packets.map(\.type) == [16, 1] })
        connection.resize(Self.size)
        #expect(await waitUntil { host.packets.count == 3 })
        try await Task.sleep(for: .milliseconds(400))
        #expect(host.packets.map(\.type) == [16, 1, 3])
        #expect(host.packets.last?.columns == 80)
    }

    /// A new surface reports Ghostty's default grid, then its view's own a few milliseconds later. The host sends
    /// the screen at the first size it gets and resizes the program to it, so it must get only the view's.
    @Test func theSurfacesDefaultSizeIsNotSentBeforeTheViewsOwn() async throws {
        let host = try FakeSessionServer(onHello: { $0.write("meridian-host 1\n") },
                                         onSize: { $0.write("the screen") })
        defer { host.close() }
        let output = OutputBox()
        let connection = SessionConnection(path: host.path, streamID: "test-default-size", helloTimeout: .seconds(5),
                                           onDisconnect: {})
        connection.connect(restoreCodexMouseReporting: false, output: output.append)
        connection.resize(InMemoryTerminalViewport(columns: 49, rows: 17, widthPixels: 800, heightPixels: 600))
        #expect(await waitUntil { host.packets.map(\.type) == [16, 1] })
        try await Task.sleep(for: .milliseconds(40))
        connection.resize(Self.size)
        #expect(await waitUntil { output.text.contains("the screen") })
        try await Task.sleep(for: .milliseconds(400))
        #expect(host.packets.filter { $0.type == 3 }.map(\.columns) == [80])
    }

    @Test func dtachPathIsUnchanged() async throws {
        let dtach = try FakeSessionServer(onAttach: { $0.write("new output") })
        defer { dtach.close() }
        let output = OutputBox()
        let connection = SessionConnection(path: dtach.path, streamID: "test-dtach", onDisconnect: {})
        connection.connect(restoreCodexMouseReporting: true, output: output.append)
        connection.resize(Self.size)

        #expect(await waitUntil { dtach.packets.count >= 4 })
        try await Task.sleep(for: .milliseconds(300))
        let packets = dtach.packets
        #expect(packets.map(\.type) == [16, 1, 4, 4])
        guard packets.count == 4 else { return }
        #expect(packets[2].length == 3 && packets[3].length == 3)
        #expect(packets[2].columns == 79 && packets[2].rows == 24)
        #expect(packets[3].columns == 80 && packets[3].rows == 24)
        #expect(packets[3].time.timeIntervalSince(packets[2].time) >= 0.1)
        #expect(await waitUntil { output.text == Self.seed + "new output" })
    }

    @Test func dtachPathSeedsNothingUnlessAsked() async throws {
        let dtach = try FakeSessionServer(onAttach: { $0.write("new output") })
        defer { dtach.close() }
        let output = OutputBox()
        let connection = SessionConnection(path: dtach.path, streamID: "test-dtach", onDisconnect: {})
        connection.connect(restoreCodexMouseReporting: false, output: output.append)
        connection.resize(Self.size)
        #expect(await waitUntil { output.text == "new output" })
    }

    @Test func answerSplitAcrossReadsIsNotShown() async throws {
        let host = try FakeSessionServer(onHello: { client in
            client.write("meridian-")
            usleep(80_000)
            client.write("host 1\n")
        }, onSize: { $0.write("only this") })
        defer { host.close() }
        let output = OutputBox()
        let connection = SessionConnection(path: host.path, streamID: "test-split", helloTimeout: .seconds(5),
                                           onDisconnect: {})
        connection.connect(restoreCodexMouseReporting: false, output: output.append)
        connection.resize(Self.size)

        #expect(await waitUntil { output.text.contains("only this") })
        #expect(output.text == "only this")
        #expect(host.packets.map(\.type) == [16, 1, 3])
    }

    @Test func aLateAnswerIsNotShown() async throws {
        // A busy Mac delivers the answer after the wait: the dtach path is kept, and the line is still dropped.
        let host = try FakeSessionServer(onHello: { client in
            // meridian-host answers only before the attach, so the line still comes first.
            usleep(400_000)
            client.write("meridian-host 1\n")
            client.write("after the answer")
        })
        defer { host.close() }
        let output = OutputBox()
        let connection = SessionConnection(path: host.path, streamID: "test-late", helloTimeout: .milliseconds(20),
                                           onDisconnect: {})
        connection.connect(restoreCodexMouseReporting: false, output: output.append)
        connection.resize(Self.size)

        #expect(await waitUntil { output.text.contains("after the answer") })
        #expect(output.text == "after the answer")
        #expect(host.packets.prefix(3).map(\.type) == [16, 1, 4])
    }

    @Test func outputThatOnlyStartsLikeTheAnswerIsShown() async throws {
        let dtach = try FakeSessionServer(onAttach: { $0.write("meridian-hostess\n") })
        defer { dtach.close() }
        let output = OutputBox()
        let connection = SessionConnection(path: dtach.path, streamID: "test-prefix", onDisconnect: {})
        connection.connect(restoreCodexMouseReporting: false, output: output.append)
        connection.resize(Self.size)
        #expect(await waitUntil { output.text == "meridian-hostess\n" })
    }

    @Test func aLoneKeyEchoedByDtachIsShown() async throws {
        let dtach = try FakeSessionServer(onAttach: { $0.write("m") })
        defer { dtach.close() }
        let output = OutputBox()
        let connection = SessionConnection(path: dtach.path, streamID: "test-echo", onDisconnect: {})
        connection.connect(restoreCodexMouseReporting: false, output: output.append)
        connection.resize(Self.size)
        #expect(await waitUntil { output.text == "m" })
    }

    @Test func aLastKeyBeforeDtachClosesIsShown() async throws {
        let dtach = try FakeSessionServer(onAttach: { $0.write("m"); $0.hangUp() })
        defer { dtach.close() }
        let output = OutputBox()
        let ended = OutputBox()
        let connection = SessionConnection(path: dtach.path, streamID: "test-last-key",
                                           onDisconnect: { ended.append(Data("ended".utf8)) })
        connection.connect(restoreCodexMouseReporting: false, output: output.append)
        connection.resize(Self.size)
        // The end reaches onDisconnect through the main queue, which other suites' tests can hold for seconds
        // in a full run on a busy Mac: 7.7 s once at a load of 38, while the stream itself ended after 0.1 s.
        #expect(await waitUntil(seconds: 30) { ended.text == "ended" })
        #expect(output.text == "m")
    }

    @Test func inputIsPassedOnWhileWaitingForTheAnswer() async throws {
        let dtach = try FakeSessionServer()
        defer { dtach.close() }
        let connection = SessionConnection(path: dtach.path, streamID: "test-input", helloTimeout: .seconds(5),
                                           onDisconnect: {})
        connection.connect(restoreCodexMouseReporting: false, output: { _ in })
        connection.write(Data("typed".utf8))
        #expect(await waitUntil { dtach.input == "typed" })
    }

    @MainActor
    @Test(.enabled(if: ProcessInfo.processInfo.environment["MERIDIAN_HOST_BINARY"] != nil,
                   "set MERIDIAN_HOST_BINARY to a built meridian-host to run it"))
    func aQuietProgramShowsItsScreen() async throws {
        let binary = try #require(ProcessInfo.processInfo.environment["MERIDIAN_HOST_BINARY"])
        let folder = "/tmp/mhost-\(UUID().uuidString.prefix(8))"
        try FileManager.default.createDirectory(atPath: folder, withIntermediateDirectories: false)
        let socket = folder + "/s"
        let pids = folder + "/pids"
        defer {
            // The host is the shell's parent; the shell became `sleep`.
            let text = (try? String(contentsOfFile: pids, encoding: .utf8)) ?? ""
            for pid in text.split(whereSeparator: \.isWhitespace).compactMap({ Int32($0) }) where pid > 1 {
                kill(pid, SIGTERM)
            }
            try? FileManager.default.removeItem(atPath: folder)
        }
        let start = Process()
        start.executableURL = URL(fileURLWithPath: binary)
        start.arguments = ["-n", socket, "/bin/sh", "-c",
                           "echo $PPID $$ > \(pids); printf 'quiet line one\\nquiet line two\\n'; exec sleep 600"]
        try start.run()
        start.waitUntilExit()
        #expect(start.terminationStatus == 0)
        try await Task.sleep(for: .milliseconds(500))

        let view = NSHostingView(rootView: StreamTerminal(streamID: "quiet", appearance: "", socket: socket))
        view.frame = NSRect(x: -10000, y: -10000, width: 640, height: 400)
        let window = NSWindow(contentRect: view.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = view
        window.orderBack(nil)
        defer { window.orderOut(nil) }

        func find(_ v: NSView) -> WorkstreamTerminalView? {
            v as? WorkstreamTerminalView ?? v.subviews.lazy.compactMap(find).first
        }
        var text = ""
        for _ in 0..<200 {
            window.layoutIfNeeded()
            if let terminal = find(view), let size = terminal.surface?.size(), size.columns > 0 {
                text = terminal.surface?.readCells(0...(Int(size.columns) * Int(size.rows) - 1),
                                                   columns: Int(size.columns), viewport: true)?.text ?? ""
                if text.contains("quiet line one"), text.contains("quiet line two") { break }
            }
            try await Task.sleep(for: .milliseconds(50))
        }
        print("meridian-host view text <<<\n\(text.trimmingCharacters(in: .whitespacesAndNewlines))\n>>>")
        #expect(text.contains("quiet line one"))
        #expect(text.contains("quiet line two"))
    }

    /// A real meridian-host whose answer comes after the app chose the dtach way: the app keeps that way and its
    /// narrow redraw, and shows the screen without the answer.
    @Test(.enabled(if: ProcessInfo.processInfo.environment["MERIDIAN_HOST_BINARY"] != nil,
                   "set MERIDIAN_HOST_BINARY to a built meridian-host to run it"))
    func aLateAnswerFromARealHostShowsTheScreen() async throws {
        let binary = try #require(ProcessInfo.processInfo.environment["MERIDIAN_HOST_BINARY"])
        let folder = "/tmp/mhost-\(UUID().uuidString.prefix(8))"
        try FileManager.default.createDirectory(atPath: folder, withIntermediateDirectories: false)
        let socket = folder + "/s"
        let pids = folder + "/pids"
        defer {
            let text = (try? String(contentsOfFile: pids, encoding: .utf8)) ?? ""
            for pid in text.split(whereSeparator: \.isWhitespace).compactMap({ Int32($0) }) where pid > 1 {
                kill(pid, SIGTERM)
            }
            try? FileManager.default.removeItem(atPath: folder)
        }
        let start = Process()
        start.executableURL = URL(fileURLWithPath: binary)
        start.arguments = ["-n", socket, "/bin/sh", "-c", "echo $PPID $$ > \(pids); echo late line; exec sleep 600"]
        try start.run()
        start.waitUntilExit()
        try await Task.sleep(for: .milliseconds(300))
        let output = OutputBox()
        let connection = SessionConnection(path: socket, streamID: "test-late-real", helloTimeout: .milliseconds(0),
                                           onDisconnect: {})
        connection.connect(restoreCodexMouseReporting: false, output: output.append)
        connection.resize(Self.size)
        #expect(await waitUntil { output.text.contains("late line") })
        try await Task.sleep(for: .milliseconds(300))
        #expect(!output.text.contains("meridian-host"))
    }

    private func waitUntil(seconds: Int = 5, _ condition: () -> Bool) async -> Bool {
        for _ in 0..<(seconds * 40) {
            if condition() { return true }
            try? await Task.sleep(for: .milliseconds(25))
        }
        return condition()
    }
}

private final class OutputBox: @unchecked Sendable {
    private let lock = NSLock()
    private var data = Data()

    var text: String {
        lock.lock()
        defer { lock.unlock() }
        return String(decoding: data, as: UTF8.self)
    }

    @Sendable func append(_ bytes: Data) {
        lock.lock()
        data.append(bytes)
        lock.unlock()
    }
}

/// A socket that records dtach's 10-byte packets. It ignores a hello unless `onHello` is given, as dtach does.
private final class FakeSessionServer: @unchecked Sendable {
    struct Packet {
        let type: UInt8
        let length: UInt8
        let payload: [UInt8]
        let time: Date
        var rows: UInt16 { UInt16(payload[0]) | UInt16(payload[1]) << 8 }
        var columns: UInt16 { UInt16(payload[2]) | UInt16(payload[3]) << 8 }
    }

    final class Client: @unchecked Sendable {
        fileprivate let fd: Int32
        fileprivate init(fd: Int32) { self.fd = fd }
        func write(_ text: String) {
            let bytes = Array(text.utf8)
            _ = bytes.withUnsafeBytes { Darwin.write(fd, $0.baseAddress, $0.count) }
        }
        /// End the stream, as a session server does when its program ends.
        func hangUp() { Darwin.shutdown(fd, SHUT_WR) }
    }

    let path: String
    private let listenFD: Int32
    private let lock = NSLock()
    private var received: [Packet] = []
    private var typed = Data()
    private var client: Int32 = -1
    private var closed = false
    private let onHello: ((Client) -> Void)?
    private let onAttach: ((Client) -> Void)?
    private let onSize: ((Client) -> Void)?
    private let queue = DispatchQueue(label: "meridian.test.fake-session", attributes: .concurrent)

    var packets: [Packet] {
        lock.lock()
        defer { lock.unlock() }
        return received
    }

    var input: String {
        lock.lock()
        defer { lock.unlock() }
        return String(decoding: typed, as: UTF8.self)
    }

    init(onHello: ((Client) -> Void)? = nil, onAttach: ((Client) -> Void)? = nil,
         onSize: ((Client) -> Void)? = nil) throws {
        self.onHello = onHello
        self.onAttach = onAttach
        self.onSize = onSize
        let socketPath = "/tmp/ms-\(UUID().uuidString.prefix(12)).sock"
        path = socketPath
        unlink(socketPath)
        let fd = Darwin.socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { throw POSIXError(.EIO) }
        var addr = sockaddr_un()
        addr.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(socketPath.utf8)
        withUnsafeMutableBytes(of: &addr.sun_path) { raw in
            for (index, byte) in bytes.enumerated() where index < raw.count - 1 { raw[index] = byte }
        }
        let bound = withUnsafePointer(to: &addr) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard bound == 0, Darwin.listen(fd, 4) == 0 else {
            Darwin.close(fd)
            throw POSIXError(.EIO)
        }
        listenFD = fd
        queue.async { [weak self] in self?.serve() }
    }

    private func serve() {
        let fd = Darwin.accept(listenFD, nil, nil)
        guard fd >= 0 else { return }
        lock.lock()
        if closed {
            lock.unlock()
            Darwin.close(fd)
            return
        }
        client = fd
        lock.unlock()
        let peer = Client(fd: fd)
        var sizes = 0
        var bytes = [UInt8](repeating: 0, count: 10)
        while true {
            var offset = 0
            while offset < 10 {
                let n = bytes.withUnsafeMutableBytes { Darwin.read(fd, $0.baseAddress! + offset, 10 - offset) }
                if n <= 0 { return }
                offset += n
            }
            let packet = Packet(type: bytes[0], length: bytes[1], payload: Array(bytes[2...]), time: Date())
            lock.lock()
            received.append(packet)
            if packet.type == 0 { typed.append(contentsOf: bytes[2..<(2 + min(Int(bytes[1]), 8))]) }
            lock.unlock()
            switch packet.type {
            case 16: if let onHello { queue.async { onHello(peer) } }
            case 1: onAttach?(peer)
            case 3, 4:
                sizes += 1
                if sizes == 1 { onSize?(peer) }
            default: break
            }
        }
    }

    func close() {
        lock.lock()
        closed = true
        let fd = client
        lock.unlock()
        if fd >= 0 { Darwin.close(fd) }
        Darwin.shutdown(listenFD, SHUT_RDWR)
        Darwin.close(listenFD)
        unlink(path)
    }
}
