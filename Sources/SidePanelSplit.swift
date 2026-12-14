import SwiftUI

/// The width rules for the details panel on the right of each screen.
enum SidePanelWidth {
    /// The draggable strip between the main content and the panel.
    static let handle: CGFloat = 1

    /// The width to draw: the saved width within the panel's range, narrowed so the main content keeps its minimum
    /// when the window is small, but never below the panel's own minimum. An unmeasured container (0) sets no limit.
    static func resolve(preferred: CGFloat, range: ClosedRange<CGFloat>, available: CGFloat,
                        mainMinWidth: CGFloat) -> CGFloat {
        var width = min(max(preferred, range.lowerBound), range.upperBound)
        if available > 0 { width = min(width, available - mainMinWidth - handle) }
        return max(width, range.lowerBound)
    }
}

/// Main content with a resizable details panel on its right.
///
/// HSplitView forgets a pane's width whenever the split is rebuilt, which happens on every change of screen, and it
/// ignores `idealWidth` for a pane it inserts. This view keeps each panel's width in user defaults under its own key
/// instead, so the panel opens at the width the owner last dragged it to. Separate keys keep a narrower panel on one
/// screen from shrinking the saved width of another.
///
/// The main content keeps its place in the view tree whether or not the panel is shown, so toggling the panel never
/// recreates it (and never reconnects a terminal inside it).
struct SidePanelSplit<Main: View, Panel: View>: View {
    let showsPanel: Bool
    let range: ClosedRange<CGFloat>
    let mainMinWidth: CGFloat
    @ViewBuilder let main: Main
    @ViewBuilder let panel: Panel

    @AppStorage private var savedWidth: Double
    @State private var dragWidth: CGFloat?
    @State private var dragStart: CGFloat?
    @State private var available: CGFloat = 0

    /// `widthKey` names the user default that holds this panel's width; `defaultWidth` applies until it is dragged.
    init(widthKey: String, defaultWidth: CGFloat, showsPanel: Bool, range: ClosedRange<CGFloat>, mainMinWidth: CGFloat,
         @ViewBuilder main: () -> Main, @ViewBuilder panel: () -> Panel) {
        _savedWidth = AppStorage(wrappedValue: Double(defaultWidth), widthKey)
        self.showsPanel = showsPanel
        self.range = range
        self.mainMinWidth = mainMinWidth
        self.main = main()
        self.panel = panel()
    }

    private var width: CGFloat {
        SidePanelWidth.resolve(preferred: dragWidth ?? CGFloat(savedWidth), range: range, available: available,
                               mainMinWidth: mainMinWidth)
    }

    var body: some View {
        HStack(spacing: 0) {
            main.frame(minWidth: mainMinWidth, maxWidth: .infinity, maxHeight: .infinity)
            if showsPanel {
                Divider().overlay { handle }.zIndex(1)
                // Layout priority lets the panel take its width first; the floor lets a narrow window shrink it
                // to its minimum instead of growing past the window's own minimum size.
                panel.frame(minWidth: range.lowerBound, maxWidth: width, maxHeight: .infinity).layoutPriority(1)
            }
        }
        .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { available = $0 }
    }

    /// A strip wider than the 1pt divider, so the panel edge is easy to grab.
    private var handle: some View {
        Color.clear
            .frame(width: 7)
            .contentShape(Rectangle())
            .pointerStyle(.columnResize)
            .gesture(
                DragGesture(minimumDistance: 1, coordinateSpace: .global)
                    .onChanged { drag in
                        let start = dragStart ?? width
                        dragStart = start
                        dragWidth = SidePanelWidth.resolve(preferred: start - drag.translation.width, range: range,
                                                           available: available, mainMinWidth: mainMinWidth)
                    }
                    .onEnded { _ in
                        if let dragWidth { savedWidth = Double(dragWidth) }
                        dragWidth = nil
                        dragStart = nil
                    }
            )
            .accessibilityHidden(true)
    }
}
