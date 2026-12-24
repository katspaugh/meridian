import Foundation
import GhosttyTerminal
import Network

/// Connect the Ghostty surface directly to the persistent session server: a meridian-host, or dtach for
/// terminals started before it. Closing a surface releases its socket without waiting for a PTY child to exit.
final class SessionConnection: @unchecked Sendable {
    private enum Host: String { case unknown, meridianHost = "meridian-host", dtach }

    private let queue = DispatchQueue(label: "local.meridian.session")
    private let socket: NWConnection
    private let streamID: String
    private let onDisconnect: () -> Void
    private let helloTimeout: DispatchTimeInterval
    // Everything below is accessed only on queue.
    private var output: (@Sendable (Data) -> Void)?
    private var restoreCodexMouseReporting = false
    private var viewport: InMemoryTerminalViewport?
    private var host = Host.unknown
    private var answer = HelloAnswer()
    private var held = Data()
    private var attached = false
    private var finished = false
    private var sizesReported = 0
    private var sizeSent: InMemoryTerminalViewport?
    private var defaultSizeWait: DispatchWorkItem?
    private var attachedAt = DispatchTime.now()

    init(path: String, streamID: String, helloTimeout: DispatchTimeInterval = .milliseconds(100),
         onDisconnect: @escaping () -> Void) {
        socket = NWConnection(to: .unix(path: path), using: .tcp)
        self.streamID = streamID
        self.helloTimeout = helloTimeout
        self.onDisconnect = onDisconnect
    }

    deinit { socket.cancel() }

    func start(restoreCodexMouseReporting: Bool) -> InMemoryTerminalSession {
        let session = InMemoryTerminalSession(write: { data in
            self.write(data)
        }, resize: { size in
            self.resize(size)
        })
        connect(restoreCodexMouseReporting: restoreCodexMouseReporting) { [weak session] data in
            session?.receive(data)
        }
        return session
    }

    /// Bytes the terminal typed, for the program.
    func write(_ data: Data) {
        queue.async { self.sendInput(data) }
    }

    /// The view's grid changed.
    func resize(_ size: InMemoryTerminalViewport) {
        queue.async {
            guard size.rows > 0, size.columns > 0 else { return }
            let firstSize = self.viewport == nil
            self.viewport = size
            self.sizesReported += 1
            guard self.attached else { return }
            if self.host == .meridianHost { self.sendHostSize() }
            else if firstSize { self.redraw() }
            else { self.sendSize(size, redraw: false) }
        }
    }

    /// Connect and pass what the session prints to `output`, on this connection's queue.
    func connect(restoreCodexMouseReporting: Bool, output: @escaping @Sendable (Data) -> Void) {
        queue.async {
            self.output = output
            self.restoreCodexMouseReporting = restoreCodexMouseReporting
        }
        socket.stateUpdateHandler = { [weak self] state in
            guard let self else { return }
            switch state {
            case .ready:
                // A meridian-host answers a hello before the attach; dtach ignores it.
                self.send(Data([16] + Array(repeating: 0, count: 9)))
                self.receive()
                self.queue.asyncAfter(deadline: .now() + self.helloTimeout) { [weak self] in
                    self?.attachDtach()
                }
            case .waiting, .failed:
                self.finish(code: 1)
            default: break
            }
        }
        socket.start(queue: queue)
    }

    /// The host answered: it sends the whole screen once it knows the view's size, so no redraw is needed.
    private func attachMeridianHost() {
        guard host == .unknown, !finished else {
            if host == .dtach { WorkstreamLog.record("stream=\(streamID) meridian-host answered late, kept the dtach way") }
            return
        }
        host = .meridianHost
        attached = true
        attachedAt = .now()
        WorkstreamLog.record("stream=\(streamID) meridian-host socket attached")
        send(Data([1] + Array(repeating: 0, count: 9)))
        sendHostSize()
        flushHeld()
    }

    /// A new surface first reports Ghostty's default grid and its view's own a few milliseconds later. The host
    /// sends the screen at the first size it gets and resizes the program to it, so the first size waits for the
    /// next one, at most a quarter of a second.
    private func sendHostSize() {
        guard let size = viewport, size != sizeSent else { return }
        if sizesReported < 2, defaultSizeWait == nil {
            let wait = DispatchWorkItem { [weak self] in
                guard let self else { return }
                self.sizesReported = max(self.sizesReported, 2)
                self.sendHostSize()
            }
            defaultSizeWait = wait
            queue.asyncAfter(deadline: .now() + .milliseconds(250), execute: wait)
            return
        }
        if sizesReported < 2 { return }
        defaultSizeWait?.cancel()
        if sizeSent == nil {
            let waited = (DispatchTime.now().uptimeNanoseconds - attachedAt.uptimeNanoseconds) / 1_000_000
            WorkstreamLog.record("stream=\(streamID) meridian-host size \(size.columns)x\(size.rows) sent \(waited) ms after the attach")
        }
        sizeSent = size
        sendSize(size, redraw: false)
    }

    /// No answer: dtach, which streams new output only.
    private func attachDtach() {
        guard host == .unknown, !finished else { return }
        host = .dtach
        attached = true
        WorkstreamLog.record("stream=\(streamID) dtach socket attached")
        send(Data([1] + Array(repeating: 0, count: 9)))
        redraw()
        // A fresh Ghostty surface misses the mouse modes Codex enabled at startup, so wheel events stay local.
        // Seed the surface before any output; the TUI can change modes later.
        if restoreCodexMouseReporting { output?(Data("\u{1b}[?1000h\u{1b}[?1006h".utf8)) }
        flushHeld()
        releaseStalePrefix()
    }

    private func flushHeld() {
        guard !held.isEmpty else { return }
        output?(held)
        held = Data()
    }

    /// Output from the socket, without the hello's answer however it was split or delayed.
    private func received(_ data: Data) {
        let (bytes, answered) = answer.strip(data)
        if answered { attachMeridianHost() }
        if host == .dtach { releaseStalePrefix() }
        guard !bytes.isEmpty else { return }
        if host == .unknown { held.append(bytes) } else { output?(bytes) }
    }

    /// On the dtach way, output that only starts like the answer, such as one echoed key, is shown after a second.
    private func releaseStalePrefix() {
        guard answer.isHolding else { return }
        queue.asyncAfter(deadline: .now() + .seconds(1)) { [weak self] in
            guard let self, !self.finished else { return }
            let bytes = self.answer.release()
            if !bytes.isEmpty { self.output?(bytes) }
        }
    }

    /// The stream ended: output held while looking for the answer is the program's last.
    private func releaseAll() {
        held.append(answer.release())
        flushHeld()
    }

    private func redraw() {
        guard let size = viewport else { return }
        guard size.columns > 1 else { sendSize(size, redraw: true); return }
        // TUI clients may skip painting when attached at the previous grid size.
        var narrow = size
        narrow.columns -= 1
        sendSize(narrow, redraw: true)
        queue.asyncAfter(deadline: .now() + .milliseconds(150)) { [weak self] in
            if let self, let current = self.viewport { self.sendSize(current, redraw: true) }
        }
    }

    // dtach.h: type, length/redraw method, then eight bytes of input or a native winsize.
    private func sendSize(_ size: InMemoryTerminalViewport, redraw: Bool) {
        var packet = Data([redraw ? 4 : 3, redraw ? 3 : 0])
        var dimensions = winsize(ws_row: size.rows, ws_col: size.columns,
                                 ws_xpixel: UInt16(clamping: size.widthPixels),
                                 ws_ypixel: UInt16(clamping: size.heightPixels))
        withUnsafeBytes(of: &dimensions) { packet.append(contentsOf: $0) }
        send(packet)
    }

    private func sendInput(_ data: Data) {
        guard !data.isEmpty else { return }
        var packets = Data()
        for offset in stride(from: data.startIndex, to: data.endIndex, by: 8) {
            let end = min(offset + 8, data.endIndex)
            let count = end - offset
            packets.append(contentsOf: [0, UInt8(count)])
            packets.append(contentsOf: data[offset..<end])
            packets.append(contentsOf: repeatElement(0, count: 8 - count))
        }
        send(packets)
    }

    private func send(_ data: Data) {
        guard !finished else { return }
        socket.send(content: data, completion: .contentProcessed { [weak self] error in
            if error != nil { self?.finish(code: 1) }
        })
    }

    private func receive() {
        socket.receive(minimumIncompleteLength: 1, maximumLength: 32768) { [weak self] data, _, end, error in
            guard let self, !self.finished else { return }
            if let data { self.received(data) }
            if end || error != nil {
                self.releaseAll()
                self.finish(code: error == nil ? 0 : 1)
            } else { self.receive() }
        }
    }

    private func finish(code: UInt32) {
        guard !finished else { return }
        finished = true
        socket.cancel()
        WorkstreamLog.record("stream=\(streamID) \(host.rawValue) socket closed status=\(code)")
        // EOF is a transport event, not a newly spawned command failing.
        // Reporting a zero-runtime process exit makes Ghostty show its launch-error screen.
        DispatchQueue.main.async(execute: onDisconnect)
    }
}

/// Removes the line a meridian-host answers a hello with from the start of a stream. Bytes that could still
/// be the line are held; the first byte that cannot be ends the search, and what was held is passed on.
struct HelloAnswer {
    static let line = Data("meridian-host 1\n".utf8)
    private var pending: Data? = Data()

    var isHolding: Bool { pending?.isEmpty == false }

    /// Stop looking for the line and return what was held.
    mutating func release() -> Data {
        defer { pending = nil }
        return pending ?? Data()
    }

    /// The bytes to show, and whether the line was found in this call.
    mutating func strip(_ data: Data) -> (Data, Bool) {
        guard var buffer = pending else { return (data, false) }
        buffer.append(data)
        if buffer.starts(with: Self.line) {
            pending = nil
            return (Data(buffer.dropFirst(Self.line.count)), true)
        }
        if Self.line.starts(with: buffer) {
            pending = buffer
            return (Data(), false)
        }
        pending = nil
        return (buffer, false)
    }
}
