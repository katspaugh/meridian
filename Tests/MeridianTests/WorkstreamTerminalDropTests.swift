import AppKit
import Darwin
import SwiftUI
import Testing
@testable import Meridian

@MainActor
@Suite("WorkstreamTerminalDrop", .serialized)
struct WorkstreamTerminalDropTests {
    @Test func hiddenLastTabDoesNotInterceptDragDestinationFromVisibleFirstTab() {
        let frame = NSRect(x: 0, y: 0, width: 400, height: 300)
        let window = NSWindow(contentRect: frame, styleMask: [.titled], backing: .buffered, defer: false)
        let container = NSView(frame: frame)
        window.contentView = container

        // Matches the ZStack order in MainWindowView: first tab (Claude), last tab (Antigravity).
        let claude = WorkstreamTerminalView(frame: frame)
        let agy = WorkstreamTerminalView(frame: frame)
        container.addSubview(claude)
        container.addSubview(agy)

        let expectedTypes = claude.registeredDraggedTypes
        #expect(expectedTypes.contains(.fileURL))
        #expect(expectedTypes.contains(.png))

        let drag = FakeDrag()
        defer { drag.release() }
        drag.pasteboard.writeObjects([URL(fileURLWithPath: "/tmp/screenshot.png") as NSURL])

        // Claude is selected; agy (last tab) is hidden behind it.
        claude.setSurfaceVisible(true)
        agy.setSurfaceVisible(false)

        #expect(!claude.isHidden)
        #expect(claude.registeredDraggedTypes == expectedTypes)
        #expect(agy.isHidden)
        #expect(agy.registeredDraggedTypes.isEmpty)
        #expect(container.hitTest(NSPoint(x: 200, y: 150)) === claude)
        #expect(claude.draggingEntered(drag) == .copy)
        #expect(claude.draggingUpdated(drag) == .copy)
        #expect(agy.draggingEntered(drag) == [])
        #expect(agy.draggingUpdated(drag) == [])
        #expect(!agy.performDragOperation(drag))

        // Switch to agy: Claude unregisters drops and agy restores them.
        claude.setSurfaceVisible(false)
        agy.setSurfaceVisible(true)

        #expect(claude.isHidden)
        #expect(claude.registeredDraggedTypes.isEmpty)
        #expect(!agy.isHidden)
        #expect(agy.registeredDraggedTypes == expectedTypes)
        #expect(container.hitTest(NSPoint(x: 200, y: 150)) === agy)
        #expect(agy.draggingEntered(drag) == .copy)
        #expect(claude.draggingEntered(drag) == [])

        // Repeated hides must not forget the original drop types when shown again.
        claude.setSurfaceVisible(false)
        claude.setSurfaceVisible(true)
        agy.setSurfaceVisible(false)

        #expect(!claude.isHidden)
        #expect(claude.registeredDraggedTypes == expectedTypes)
        #expect(agy.isHidden)
        #expect(agy.registeredDraggedTypes.isEmpty)
        #expect(container.hitTest(NSPoint(x: 200, y: 150)) === claude)
    }

    @Test func hiddenTabRejectsRawImageDropWhileVisibleTabAcceptsIt() {
        let frame = NSRect(x: 0, y: 0, width: 400, height: 300)
        let claude = WorkstreamTerminalView(frame: frame)
        let agy = WorkstreamTerminalView(frame: frame)

        claude.setSurfaceVisible(true)
        agy.setSurfaceVisible(false)

        let drag = FakeDrag()
        defer { drag.release() }
        drag.pasteboard.declareTypes([.png], owner: nil)
        drag.pasteboard.setData(Self.onePixelPNG, forType: .png)

        #expect(claude.draggingEntered(drag) == .copy)
        #expect(agy.draggingEntered(drag) == [])
        #expect(!agy.performDragOperation(drag))
    }

    @Test func zStackStreamTerminalsRouteImageDropToVisibleTabNotLastTab() async throws {
        let claudeSocket = try MockDtachSocket()
        let agySocket = try MockDtachSocket()
        defer {
            claudeSocket.close()
            agySocket.close()
        }

        let model = StackedTabsModel(selectedID: "claude")
        let host = NSHostingView(rootView: StackedStreamTerminalsView(
            model: model,
            tabs: [
                .init(id: "claude", socket: claudeSocket.path),
                .init(id: "agy", socket: agySocket.path),
            ]
        ))
        let frame = NSRect(x: 0, y: 0, width: 480, height: 320)
        host.frame = frame

        let window = NSWindow(contentRect: frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.contentView = host
        window.layoutIfNeeded()

        // Wait for both StreamTerminal surfaces to mount and attach to their dtach sockets.
        var terminalViews: [WorkstreamTerminalView] = []
        for _ in 0..<80 {
            window.layoutIfNeeded()
            terminalViews = Self.findViews(of: WorkstreamTerminalView.self, in: host)
            if terminalViews.count == 2, claudeSocket.connected, agySocket.connected { break }
            try await Task.sleep(for: .milliseconds(50))
        }
        #expect(terminalViews.count == 2)
        #expect(claudeSocket.connected)
        #expect(agySocket.connected)

        // Wait for initial visibility synchronization.
        for _ in 0..<40 {
            window.layoutIfNeeded()
            if terminalViews.filter({ !$0.isHidden }).count == 1,
               terminalViews.filter({ !$0.registeredDraggedTypes.isEmpty }).count == 1 {
                break
            }
            try await Task.sleep(for: .milliseconds(25))
        }

        let dropPoint = NSPoint(x: 240, y: 160)

        // With Claude selected (first tab) and agy hidden (last tab), a drop lands in Claude.
        let firstDrag = FakeDrag()
        defer { firstDrag.release() }
        firstDrag.pasteboard.writeObjects([URL(fileURLWithPath: "/tmp/claude-image.png") as NSURL])

        let firstTarget = try #require(Self.topmostDragDestination(in: host, at: dropPoint, pasteboard: firstDrag.pasteboard) as? WorkstreamTerminalView)
        #expect(firstTarget.draggingEntered(firstDrag) == .copy)
        #expect(firstTarget.performDragOperation(firstDrag))

        let claudeText = await claudeSocket.waitForInput(containing: "/tmp/claude-image.png")
        #expect(claudeText.contains("/tmp/claude-image.png"))
        #expect(agySocket.receivedInput().isEmpty)

        // Switch to agy (last tab): drops now land in agy and not Claude.
        model.selectedID = "agy"
        for _ in 0..<40 {
            window.layoutIfNeeded()
            if firstTarget.isHidden,
               terminalViews.filter({ !$0.isHidden }).count == 1,
               terminalViews.filter({ !$0.registeredDraggedTypes.isEmpty }).count == 1 {
                break
            }
            try await Task.sleep(for: .milliseconds(25))
        }
        #expect(firstTarget.isHidden)
        #expect(firstTarget.registeredDraggedTypes.isEmpty)

        let secondDrag = FakeDrag()
        defer { secondDrag.release() }
        secondDrag.pasteboard.writeObjects([URL(fileURLWithPath: "/tmp/agy-image.png") as NSURL])

        let secondTarget = try #require(Self.topmostDragDestination(in: host, at: dropPoint, pasteboard: secondDrag.pasteboard) as? WorkstreamTerminalView)
        #expect(secondTarget !== firstTarget)
        #expect(secondTarget.draggingEntered(secondDrag) == .copy)
        #expect(secondTarget.performDragOperation(secondDrag))

        let agyText = await agySocket.waitForInput(containing: "/tmp/agy-image.png")
        #expect(agyText.contains("/tmp/agy-image.png"))
        #expect(!claudeSocket.receivedInput().contains("/tmp/agy-image.png"))

        // Switch back to Claude: drops return to Claude.
        model.selectedID = "claude"
        for _ in 0..<40 {
            window.layoutIfNeeded()
            if !firstTarget.isHidden, secondTarget.isHidden, !firstTarget.registeredDraggedTypes.isEmpty {
                break
            }
            try await Task.sleep(for: .milliseconds(25))
        }
        let thirdTarget = try #require(Self.topmostDragDestination(in: host, at: dropPoint, pasteboard: firstDrag.pasteboard) as? WorkstreamTerminalView)
        #expect(thirdTarget === firstTarget)
    }

    private static func findViews<T: NSView>(of type: T.Type, in root: NSView) -> [T] {
        var result: [T] = []
        if let match = root as? T { result.append(match) }
        for child in root.subviews {
            result.append(contentsOf: findViews(of: type, in: child))
        }
        return result
    }

    /// Mirrors AppKit's front-to-back drag destination search: skips hidden subtrees
    /// and returns the topmost view under `point` registered for a matching pasteboard type.
    private static func topmostDragDestination(in view: NSView, at pointInWindow: NSPoint, pasteboard: NSPasteboard) -> NSView? {
        guard !view.isHidden else { return nil }
        let local = view.convert(pointInWindow, from: nil)
        guard view.bounds.contains(local) else { return nil }
        for child in view.subviews.reversed() {
            if let hit = topmostDragDestination(in: child, at: pointInWindow, pasteboard: pasteboard) {
                return hit
            }
        }
        let registered = view.registeredDraggedTypes
        if !registered.isEmpty, pasteboard.availableType(from: registered) != nil {
            return view
        }
        return nil
    }

    private static let onePixelPNG: Data = {
        let rep = NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: 1, pixelsHigh: 1, bitsPerSample: 8, samplesPerPixel: 4,
            hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0
        )!
        return rep.representation(using: .png, properties: [:])!
    }()
}

@MainActor
private final class StackedTabsModel: ObservableObject {
    @Published var selectedID: String
    init(selectedID: String) { self.selectedID = selectedID }
}

private struct StackedTabEntry: Identifiable {
    let id: String
    let socket: String
}

@MainActor
private struct StackedStreamTerminalsView: View {
    @ObservedObject var model: StackedTabsModel
    let tabs: [StackedTabEntry]

    var body: some View {
        ZStack {
            ForEach(tabs) { entry in
                let visible = entry.id == model.selectedID
                StreamTerminal(streamID: entry.id, appearance: "", socket: entry.socket, visible: visible)
                    .id(entry.id)
                    .opacity(visible ? 1 : 0)
                    .allowsHitTesting(visible)
                    .accessibilityHidden(!visible)
                    .zIndex(visible ? 1 : 0)
            }
        }
        .frame(width: 480, height: 320)
    }
}

/// Minimal UNIX-socket server speaking dtach's 10-byte client packet framing (type 0 = input).
private final class MockDtachSocket: @unchecked Sendable {
    let path: String
    private let listenFD: Int32
    private var clientFD: Int32 = -1
    private let lock = NSLock()
    private var input = Data()
    private var isConnected = false
    private var closed = false
    private let queue = DispatchQueue(label: "meridian.test.mock-dtach")

    var connected: Bool {
        lock.lock()
        defer { lock.unlock() }
        return isConnected
    }

    init() throws {
        // Keep path short for sockaddr_un.sun_path (104 bytes on macOS).
        let socketPath = "/tmp/md-\(UUID().uuidString.prefix(12)).sock"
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
        guard bound == 0, Darwin.listen(fd, 4) == 0 else {
            Darwin.close(fd)
            throw POSIXError(.EIO)
        }
        listenFD = fd
        queue.async { [weak self] in self?.acceptLoop() }
    }

    private func acceptLoop() {
        let client = Darwin.accept(listenFD, nil, nil)
        guard client >= 0 else { return }
        lock.lock()
        if closed {
            lock.unlock()
            Darwin.close(client)
            return
        }
        clientFD = client
        isConnected = true
        lock.unlock()

        var packet = [UInt8](repeating: 0, count: 10)
        while true {
            var offset = 0
            while offset < 10 {
                let n = Darwin.read(client, &packet[offset], 10 - offset)
                if n <= 0 { return }
                offset += n
            }
            // dtach MSG_PUSH = 0: byte 1 is length (0..8), bytes 2..<(2+len) are terminal input.
            if packet[0] == 0 {
                let count = min(Int(packet[1]), 8)
                if count > 0 {
                    lock.lock()
                    input.append(contentsOf: packet[2..<(2 + count)])
                    lock.unlock()
                }
            }
        }
    }

    func receivedInput() -> String {
        lock.lock()
        defer { lock.unlock() }
        return String(decoding: input, as: UTF8.self)
    }

    func waitForInput(containing needle: String) async -> String {
        for _ in 0..<80 {
            let current = receivedInput()
            if current.contains(needle) { return current }
            try? await Task.sleep(for: .milliseconds(25))
        }
        return receivedInput()
    }

    func close() {
        lock.lock()
        closed = true
        let client = clientFD
        clientFD = -1
        lock.unlock()
        if client >= 0 { Darwin.close(client) }
        Darwin.shutdown(listenFD, SHUT_RDWR)
        Darwin.close(listenFD)
        unlink(path)
    }
}

@MainActor
private final class FakeDrag: NSObject, @MainActor NSDraggingInfo {
    let pasteboard = NSPasteboard(name: .init("meridian-drop-test-\(UUID().uuidString)"))

    override init() {
        super.init()
        pasteboard.clearContents()
    }

    func release() {
        pasteboard.releaseGlobally()
    }

    var draggingPasteboard: NSPasteboard { pasteboard }
    var draggingDestinationWindow: NSWindow? { nil }
    var draggingSourceOperationMask: NSDragOperation { .copy }
    var draggingLocation: NSPoint { .zero }
    var draggedImageLocation: NSPoint { .zero }
    var draggedImage: NSImage? { nil }
    var draggingSource: Any? { nil }
    var draggingSequenceNumber: Int { 1 }
    var draggingFormation: NSDraggingFormation = .default
    var animatesToDestination = false
    var numberOfValidItemsForDrop = 1
    var springLoadingHighlight: NSSpringLoadingHighlight { .none }

    func slideDraggedImage(to _: NSPoint) {}
    func enumerateDraggingItems(
        options _: NSDraggingItemEnumerationOptions = [],
        for _: NSView?,
        classes _: [AnyClass],
        searchOptions _: [NSPasteboard.ReadingOptionKey: Any] = [:],
        using _: (NSDraggingItem, Int, UnsafeMutablePointer<ObjCBool>) -> Void
    ) {}
    func resetSpringLoading() {}
}
