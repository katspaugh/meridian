import SwiftUI
import AppKit

enum TerminalTabDirection: Equatable {
    case next, previous

    var step: Int { self == .next ? 1 : -1 }

    /// Matches Ctrl+Tab (next) and Ctrl+Shift+Tab (previous), ignoring lock keys such as Caps Lock.
    static func from(_ event: NSEvent) -> Self? {
        guard event.type == .keyDown, isTabKey(event) else { return nil }
        let modifiers = event.modifierFlags.intersection([.command, .control, .option, .shift])
        if modifiers == .control { return .next }
        if modifiers == [.control, .shift] { return .previous }
        return nil
    }

    private static func isTabKey(_ event: NSEvent) -> Bool {
        if event.keyCode == 48 { return true }
        guard let chars = event.charactersIgnoringModifiers else { return false }
        return chars == "\t" || chars == "\u{19}"
    }
}

/// Intercepts Ctrl+Tab / Ctrl+Shift+Tab for the hosting window before AppKit's key-view
/// navigation or Ghostty's own tab bindings consume the event.
@MainActor
struct WorkstreamTabKeyMonitor: NSViewRepresentable {
    let handle: (TerminalTabDirection) -> Bool

    func makeCoordinator() -> Coordinator { Coordinator(handle: handle) }

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        context.coordinator.attach(to: view)
        return view
    }

    func updateNSView(_ nsView: NSView, context: Context) {
        context.coordinator.handle = handle
        context.coordinator.attach(to: nsView)
    }

    static func dismantleNSView(_ nsView: NSView, coordinator: Coordinator) {
        coordinator.stop()
    }

    @MainActor
    final class Coordinator {
        var handle: (TerminalTabDirection) -> Bool
        private weak var view: NSView?
        private var monitor: Any?

        init(handle: @escaping (TerminalTabDirection) -> Bool) {
            self.handle = handle
        }

        func attach(to view: NSView) {
            self.view = view
            guard monitor == nil else { return }
            monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
                guard let self else { return event }
                return self.process(event)
            }
        }

        func process(_ event: NSEvent) -> NSEvent? {
            guard let window = view?.window,
                  event.window === window,
                  window.attachedSheet == nil,
                  let direction = TerminalTabDirection.from(event) else {
                return event
            }
            return handle(direction) ? nil : event
        }

        func stop() {
            if let monitor {
                NSEvent.removeMonitor(monitor)
                self.monitor = nil
            }
        }

        deinit {
            if let monitor { NSEvent.removeMonitor(monitor) }
        }
    }
}

struct WorkstreamTerminalBar: View {
    let terminals: [WorkstreamTerminal]
    let selectedID: String
    let switching, canAdd: Bool
    /// Question workstreams are read-only, so they offer no + for another agent or shell.
    var allowsAdd = true
    let select: (WorkstreamTerminal) -> Void
    let add: (String) -> Void
    let close: (WorkstreamTerminal) -> Void

    /// The adjacent terminal tab to switch to, wrapping around at either end.
    static func adjacentTerminal(in terminals: [WorkstreamTerminal], selectedID: String?,
                                 direction: TerminalTabDirection) -> WorkstreamTerminal? {
        guard terminals.count > 1 else { return nil }
        let current = terminals.firstIndex { $0.id == selectedID } ?? 0
        let next = (current + direction.step + terminals.count) % terminals.count
        return terminals[next]
    }

    var body: some View {
        HStack(spacing: 4) {
            ScrollView(.horizontal) {
                HStack(spacing: 4) {
                    ForEach(terminals) { terminal in
                        tab(terminal)
                    }
                }
            }.scrollIndicators(.hidden)
            if allowsAdd {
            Menu {
                Button("Plain terminal", systemImage: "terminal") { add("shell") }
                Button { add("claude") } label: {
                    Label { Text("Claude") } icon: { AgentIcon(provider: "claude") }
                }
                Button { add("codex") } label: {
                    Label { Text("Codex") } icon: { AgentIcon(provider: "codex") }
                }
                Button { add("opencode") } label: {
                    Label { Text("OpenCode") } icon: { AgentIcon(provider: "opencode") }
                }
                Button { add("agy") } label: {
                    Label { Text("Antigravity") } icon: { AgentIcon(provider: "agy") }
                }
            } label: { Image(systemName: "plus") }
                .menuStyle(.borderlessButton).fixedSize().padding(.horizontal, 8)
                .help("Add terminal in this workstream").accessibilityLabel("Add terminal")
                .disabled(!canAdd)
            }
        }.padding(5).background(.bar)
    }

    private func tab(_ terminal: WorkstreamTerminal) -> some View {
        Button { select(terminal) } label: {
            HStack(spacing: 6) {
                AgentIcon(provider: terminal.provider)
                Text(terminal.title)
                if terminal.state == "Needs you" {
                    Image(systemName: "exclamationmark.circle.fill").foregroundStyle(.orange)
                } else if ["Working", "Review"].contains(terminal.state) {
                    Circle().fill(stateColor(terminal.state)).frame(width: 6, height: 6)
                }
            }
            .padding(.horizontal, 9).padding(.vertical, 6)
            .background(selectedID == terminal.id ? Color.primary.opacity(0.09) : Color.clear,
                        in: RoundedRectangle(cornerRadius: 5))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain).disabled(switching)
        .accessibilityLabel(terminal.title + " · " + terminal.state)
        .accessibilityAddTraits(selectedID == terminal.id ? .isSelected : [])
        .help(terminal.title + " · " + terminal.state)
        .contextMenu {
            Button("Close Terminal") { close(terminal) }
        }
    }
}
