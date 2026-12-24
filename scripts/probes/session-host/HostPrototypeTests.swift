import AppKit
import SwiftUI
import Testing
@testable import GhosttyTerminal
@testable import Meridian

/// The app's present terminal view, attached to sockets a probe made. See README.md: this file is copied into Tests to run it.
@MainActor @Suite("HostPrototype", .serialized) struct HostPrototypeTests {
    nonisolated static var kinds: [String] { (ProcessInfo.processInfo.environment["KINDS"] ?? "").split(separator: ",").map(String.init) }
    @Test(arguments: kinds) func attach(_ kind: String) async throws {
        let folder = try #require(ProcessInfo.processInfo.environment["SPIKE"])
        let view = NSHostingView(rootView: StreamTerminal(streamID: "spike", appearance: "", socket: "\(folder)/\(kind)"))
        view.frame = NSRect(x: 0, y: 0, width: 900, height: 600)
        let window = NSWindow(contentRect: view.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = ProcessInfo.processInfo.environment["RELEASE"] == "1"
        window.contentView = view
        window.orderBack(nil)
        try await Task.sleep(for: .seconds(3))
        window.layoutIfNeeded()
        func find(_ v: NSView) -> WorkstreamTerminalView? { v as? WorkstreamTerminalView ?? v.subviews.lazy.compactMap(find).first }
        let terminal = try #require(find(view))
        let size = try #require(terminal.surface?.size())
        let text = terminal.surface?.readCells(0...(Int(size.columns) * Int(size.rows) - 1), columns: Int(size.columns), viewport: true)?.text ?? "nil"
        print("SPIKE \(kind) \(size.columns)x\(size.rows) <<<\n\(text)\n>>>")
        window.close()
    }
}
