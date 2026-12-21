import SwiftUI

/// Where each node and edge sits. Cards and edges share these coordinates, and the whole graph scales to the pane.
enum WorkflowLayout {
    static let size = CGSize(width: 668, height: 500)
    static let cardHeight: CGFloat = 64

    static func frame(_ node: WorkflowNode) -> CGRect {
        let (x, y, width): (CGFloat, CGFloat, CGFloat) = switch node {
        case .newWorkstream: (12, 20, 136)
        case .scout: (12, 104, 136)
        case .reviewBuddy: (12, 188, 136)
        case .implement: (196, 104, 136)
        case .review: (380, 104, 136)
        case .merged: (564, 104, 92)
        case .askQuestion: (12, 300, 136)
        case .researcher: (196, 300, 136)
        case .answered: (380, 300, 120)
        case .retro: (380, 416, 136)
        case .standingRules: (196, 416, 136)
        }
        return CGRect(x: x, y: y, width: width, height: cardHeight)
    }

    enum Style { case flow, rework, build, retro }

    struct Edge: Identifiable {
        let id: String
        let from, control1, control2, to: CGPoint
        let style: Style
        var label: String? = nil
        var labelAt: CGPoint = .zero
    }

    static func edges(_ summary: WorkflowSummary?) -> [Edge] {
        let s = summary
        func count(_ value: Int?) -> String? { value.map(String.init) }
        func straight(_ id: String, _ a: CGPoint, _ b: CGPoint, _ style: Style = .flow, label: String? = nil) -> Edge {
            let third = CGPoint(x: (b.x - a.x) / 3, y: (b.y - a.y) / 3)
            return Edge(id: id, from: a, control1: CGPoint(x: a.x + third.x, y: a.y + third.y),
                        control2: CGPoint(x: b.x - third.x, y: b.y - third.y), to: b, style: style, label: label,
                        labelAt: CGPoint(x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 - 9))
        }
        func intake(_ id: String, _ node: WorkflowNode, arrive y: CGFloat, _ value: Int?) -> Edge {
            let a = CGPoint(x: frame(node).maxX, y: frame(node).midY), b = CGPoint(x: frame(.implement).minX, y: y)
            return Edge(id: id, from: a, control1: CGPoint(x: a.x + 40, y: a.y), control2: CGPoint(x: b.x - 40, y: b.y),
                        to: b, style: .flow, label: count(value), labelAt: CGPoint(x: a.x + 14, y: a.y - 9))
        }
        let implement = frame(.implement), review = frame(.review), rules = frame(.standingRules)
        let researcher = frame(.researcher), answered = frame(.answered), retro = frame(.retro)
        return [
            intake("manual", .newWorkstream, arrive: implement.minY + 16, s?.intake.manual),
            intake("scout", .scout, arrive: implement.midY, s?.intake.scout),
            intake("buddy", .reviewBuddy, arrive: implement.maxY - 16, s?.intake.reviewBuddy),
            straight("handoff", CGPoint(x: implement.maxX, y: implement.midY), CGPoint(x: review.minX, y: review.midY),
                     label: count(s?.implement.handoffs)),
            straight("merged", CGPoint(x: review.maxX, y: review.midY), CGPoint(x: frame(.merged).minX, y: review.midY),
                     label: count(s?.merged)),
            // The rework loop arcs over the top, from Review back to Implement.
            Edge(id: "rework", from: CGPoint(x: review.midX - 20, y: review.minY),
                 control1: CGPoint(x: review.midX - 30, y: review.minY - 62),
                 control2: CGPoint(x: implement.midX + 30, y: implement.minY - 62),
                 to: CGPoint(x: implement.midX + 20, y: implement.minY), style: .rework,
                 label: "Changes requested · \(s?.review.changesRequested ?? 0)",
                 labelAt: CGPoint(x: (review.midX + implement.midX) / 2, y: implement.minY - 56)),
            straight("asked", CGPoint(x: frame(.askQuestion).maxX, y: researcher.midY), CGPoint(x: researcher.minX, y: researcher.midY),
                     label: count(s?.questions.asked)),
            straight("answered", CGPoint(x: researcher.maxX, y: researcher.midY), CGPoint(x: answered.minX, y: answered.midY),
                     label: count(s?.questions.answered)),
            Edge(id: "build", from: CGPoint(x: answered.minX + 30, y: answered.minY),
                 control1: CGPoint(x: answered.minX + 20, y: answered.minY - 60),
                 control2: CGPoint(x: implement.maxX - 10, y: implement.maxY + 60),
                 to: CGPoint(x: implement.maxX - 30, y: implement.maxY), style: .build,
                 label: "Build this · \(s?.questions.built ?? 0)",
                 labelAt: CGPoint(x: (answered.minX + implement.maxX) / 2 + 22, y: (answered.minY + implement.maxY) / 2 - 18)),
            // The Retro loop runs down the right side, then back to the rules both stages read.
            Edge(id: "findings", from: CGPoint(x: review.maxX - 24, y: review.maxY),
                 control1: CGPoint(x: review.maxX + 60, y: review.maxY + 120),
                 control2: CGPoint(x: retro.maxX + 70, y: retro.midY),
                 to: CGPoint(x: retro.maxX, y: retro.midY), style: .retro,
                 label: "findings, blockers", labelAt: CGPoint(x: retro.maxX + 66, y: answered.maxY + 16)),
            straight("proposals", CGPoint(x: retro.minX, y: retro.midY), CGPoint(x: rules.maxX, y: rules.midY), .retro),
            Edge(id: "rules-implement", from: CGPoint(x: rules.minX + 20, y: rules.minY),
                 control1: CGPoint(x: rules.minX - 40, y: rules.minY - 70),
                 control2: CGPoint(x: implement.minX - 46, y: implement.maxY + 60),
                 to: CGPoint(x: implement.minX + 12, y: implement.maxY), style: .retro),
            Edge(id: "rules-review", from: CGPoint(x: rules.maxX - 16, y: rules.minY),
                 control1: CGPoint(x: rules.maxX + 40, y: rules.minY - 90),
                 control2: CGPoint(x: review.minX - 10, y: review.maxY + 90),
                 to: CGPoint(x: review.minX + 20, y: review.maxY), style: .retro),
        ]
    }
}

struct WorkflowView: View {
    @ObservedObject var store: WorkflowStore
    @ObservedObject var manager: ManagerStore
    @Binding var selected: WorkflowNode?
    let panelVisible: Bool
    let streams: [Stream]
    let actions: WorkflowActions

    var body: some View {
        SidePanelSplit(widthKey: "workflowPanelWidth", defaultWidth: 290,
                       showsPanel: panelVisible && selected != nil, range: 250...340, mainMinWidth: 380) {
            VStack(spacing: 0) {
                HStack {
                    Spacer()
                    WorkflowFilters(store: store)
                }
                .padding(.horizontal, 12).padding(.vertical, 7)
                Divider()
                if let error = store.loadError {
                    Label(error, systemImage: "exclamationmark.triangle.fill")
                        .font(.callout).foregroundStyle(.red).textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 12).padding(.vertical, 8)
                        .background(Color.red.opacity(0.08))
                }
                if store.summary == nil && store.loadError == nil {
                    ProgressView("Loading workflow…").frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    WorkflowGraph(store: store, manager: manager, selected: $selected)
                }
            }
        } panel: {
            if let node = selected {
                WorkflowPanel(node: node, store: store, manager: manager, streams: streams, actions: actions,
                              select: { selected = $0 })
                    .id(node)
            }
        }
        .task(id: "\(store.period.rawValue) \(store.project)") { await store.load() }
        .onAppear { store.visible = true }
        .onDisappear { store.visible = false }
    }
}

/// The Workflow filters: period and project. The project picker becomes a menu when the pane is narrow.
struct WorkflowFilters: View {
    @ObservedObject var store: WorkflowStore

    var body: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 10) { period; project.pickerStyle(.segmented) }
            HStack(spacing: 10) { period; project.pickerStyle(.menu) }
            VStack(alignment: .trailing, spacing: 6) { period; project.pickerStyle(.menu) }
        }
    }

    private var period: some View {
        Picker("Period", selection: $store.period) {
            ForEach(WorkflowPeriod.allCases) { Text($0.title).tag($0) }
        }
        .pickerStyle(.segmented).labelsHidden().fixedSize()
        .help("Period")
    }

    private var project: some View {
        let projects = store.summary?.projects ?? []
        return Picker("Project", selection: $store.project) {
            Text("All projects").tag("all")
            ForEach(projects) { Text($0.label).tag($0.key).help($0.key) }
            if store.project != "all" && !projects.contains(where: { $0.key == store.project }) {
                Text(URL(fileURLWithPath: store.project).lastPathComponent).tag(store.project)
            }
        }
        .labelsHidden().fixedSize().help("Project")
    }
}

private struct WorkflowGraph: View {
    @ObservedObject var store: WorkflowStore
    @ObservedObject var manager: ManagerStore
    @Binding var selected: WorkflowNode?
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        GeometryReader { proxy in
            let size = WorkflowLayout.size
            let fit = min((proxy.size.width - 24) / size.width, (proxy.size.height - 24) / size.height)
            let scale = min(1.3, max(0.5, fit))
            ScrollView([.horizontal, .vertical]) {
                graph
                    .frame(width: size.width, height: size.height)
                    .scaleEffect(scale, anchor: .topLeading)
                    .frame(width: size.width * scale, height: size.height * scale, alignment: .topLeading)
                    .padding(12)
                    .frame(minWidth: proxy.size.width, minHeight: proxy.size.height)
            }
            .scrollDisabled(fit >= 0.5)
        }
        .background(GraphGrid())
        .contentShape(Rectangle())
        .onTapGesture { selected = nil }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Workflow graph")
    }

    private var graph: some View {
        let edges = WorkflowLayout.edges(store.summary)
        return ZStack(alignment: .topLeading) {
            Canvas { context, _ in
                for edge in edges { draw(edge, in: &context) }
            }
            .accessibilityHidden(true)
            ForEach(edges.filter { $0.label != nil }) { edge in
                Text(edge.label ?? "")
                    .font(.system(size: 10.5, weight: edge.style == .flow ? .regular : .medium))
                    .monospacedDigit()
                    .foregroundStyle(labelColor(edge.style))
                    .padding(.horizontal, 4).padding(.vertical, 1)
                    .background(Color(nsColor: .windowBackgroundColor).opacity(edge.style == .flow ? 0 : 0.85),
                                in: RoundedRectangle(cornerRadius: 4))
                    .fixedSize()
                    .position(edge.labelAt)
                    .accessibilityHidden(true)
            }
            ForEach(WorkflowNode.allCases) { node in
                let frame = WorkflowLayout.frame(node)
                WorkflowNodeCard(node: node, store: store, manager: manager, selected: selected == node) {
                    selected = node
                }
                .frame(width: frame.width, height: frame.height)
                .position(x: frame.midX, y: frame.midY)
            }
        }
    }

    private func color(_ style: WorkflowLayout.Style) -> Color {
        switch style {
        case .flow: Color.primary.opacity(0.32)
        case .rework: Color.red.opacity(0.7)
        case .build: Color.accentColor.opacity(0.75)
        case .retro: Color.purple.opacity(scheme == .dark ? 0.8 : 0.6)
        }
    }

    private func labelColor(_ style: WorkflowLayout.Style) -> Color {
        switch style {
        case .flow: .secondary
        case .rework: .red
        case .build: .accentColor
        case .retro: .purple
        }
    }

    private func draw(_ edge: WorkflowLayout.Edge, in context: inout GraphicsContext) {
        var path = Path()
        path.move(to: edge.from)
        path.addCurve(to: edge.to, control1: edge.control1, control2: edge.control2)
        let dashed = edge.style == .retro || edge.style == .build
        let stroke = StrokeStyle(lineWidth: 1.4, lineCap: .round, dash: dashed ? [5, 4] : [])
        context.stroke(path, with: .color(color(edge.style)), style: stroke)
        // The arrowhead follows the curve's last tangent.
        let angle = atan2(edge.to.y - edge.control2.y, edge.to.x - edge.control2.x)
        var head = Path()
        head.move(to: edge.to)
        head.addLine(to: CGPoint(x: edge.to.x - 8 * cos(angle - 0.42), y: edge.to.y - 8 * sin(angle - 0.42)))
        head.addLine(to: CGPoint(x: edge.to.x - 8 * cos(angle + 0.42), y: edge.to.y - 8 * sin(angle + 0.42)))
        head.closeSubpath()
        context.fill(head, with: .color(color(edge.style)))
    }
}

private struct GraphGrid: View {
    var body: some View {
        Canvas { context, size in
            let dot = Path(ellipseIn: CGRect(x: 0, y: 0, width: 1.6, height: 1.6))
            var y: CGFloat = 9
            while y < size.height {
                var x: CGFloat = 9
                while x < size.width {
                    context.fill(dot.offsetBy(dx: x, dy: y), with: .color(Color.primary.opacity(0.07)))
                    x += 18
                }
                y += 18
            }
        }
        .accessibilityHidden(true)
    }
}

struct WorkflowNodeCard: View {
    let node: WorkflowNode
    @ObservedObject var store: WorkflowStore
    @ObservedObject var manager: ManagerStore
    let selected: Bool
    let select: () -> Void
    @State private var hovering = false

    private var retroStyle: Bool { node == .retro || node == .standingRules }

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 10)
        let dimmed = workflowNodeDimmed(node, store: store, manager: manager)
        Button(action: select) {
            VStack(alignment: .leading, spacing: 3) {
                Text(kindLabel.uppercased())
                    .font(.system(size: 9.5, weight: .semibold)).tracking(0.6)
                    .foregroundStyle(retroStyle ? Color.purple : Color.secondary)
                    .lineLimit(1)
                Text(node.title).font(.system(size: 12.5, weight: .semibold)).lineLimit(1)
                HStack(spacing: 5) {
                    if let badge {
                        Text(badge).font(.system(size: 10, weight: .semibold)).foregroundStyle(.white)
                            .padding(.horizontal, 5).padding(.vertical, 1)
                            .background(Color.purple, in: Capsule())
                    }
                    Text(numbers).font(.system(size: 11)).monospacedDigit().foregroundStyle(.secondary).lineLimit(1)
                        .minimumScaleFactor(0.8)
                }
            }
            .padding(.horizontal, 10).padding(.vertical, 7)
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(Color(nsColor: .controlBackgroundColor), in: shape)
            .background(retroStyle ? Color.purple.opacity(0.06) : .clear, in: shape)
            .overlay {
                if selected {
                    shape.strokeBorder(Color.accentColor, lineWidth: 2)
                } else if retroStyle {
                    shape.strokeBorder(Color.purple.opacity(0.5), style: StrokeStyle(lineWidth: 1, dash: [4, 3]))
                } else {
                    shape.strokeBorder(Color.primary.opacity(hovering ? 0.25 : 0.13))
                }
            }
            .shadow(color: .black.opacity(0.06), radius: 1.5, y: 1)
            .opacity(dimmed ? 0.5 : 1)
            .contentShape(shape)
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .accessibilityLabel("\(node.title), \(node.kind)")
        .accessibilityValue([badge, numbers, dimmed ? "Off" : nil].compactMap { $0 }.joined(separator: ", "))
        .accessibilityAddTraits(selected ? .isSelected : [])
        .help(dimmed ? "\(node.title) is off" : node.title)
    }

    private var kindLabel: String {
        guard node == .retro, let retro = store.retro else { return node.kind }
        return "Retro · " + (retro.schedule == "off" ? "off" : retro.schedule)
    }

    private var badge: String? {
        guard node == .standingRules, let count = store.retro?.pending.count, count > 0 else { return nil }
        return "\(count) proposed"
    }

    private var numbers: String {
        let s = store.summary
        switch node {
        case .newWorkstream: return "⌘N · \(s?.intake.manual ?? 0)"
        case .scout: return "\(s?.intake.scout ?? 0) opened · \(s?.scout?.delivered ?? 0) delivered"
        case .reviewBuddy: return "Review requests · \(s?.intake.reviewBuddy ?? 0)"
        case .implement:
            let providers = (s?.implement.byProvider ?? [:]).sorted { ($0.value.episodes, $1.key) > ($1.value.episodes, $0.key) }
            guard !providers.isEmpty else { return "No handoffs yet" }
            return providers.map { workflowProviderName($0.key) + " \($0.value.episodes)" }.joined(separator: " · ")
        case .review:
            guard let review = s?.review, let rate = review.firstPassRate else { return "No reviews yet" }
            return "\(Int((rate * 100).rounded()))% first pass"
        case .merged: return "\(s?.merged ?? 0)"
        case .askQuestion: return "⌘⇧N · \(s?.questions.asked ?? 0)"
        case .researcher: return "\(s?.questions.answered ?? 0) answered · \(s?.questions.built ?? 0) built"
        case .answered: return "\(s?.questions.answered ?? 0)"
        case .retro:
            guard let retro = store.retro else { return "" }
            if !retro.error.isEmpty { return "Unavailable" }
            guard let last = retro.lastRun else { return "Never run" }
            return "Last run " + workflowDay(last)
        case .standingRules:
            let count = store.rules.reduce(0) { $0 + $1.rules.count }
            return "\(count) rule\(count == 1 ? "" : "s")"
        }
    }
}

@MainActor func workflowNodeDimmed(_ node: WorkflowNode, store: WorkflowStore, manager: ManagerStore) -> Bool {
    guard let bot = node.bot, let bots = manager.state?.bots else { return false }
    guard let state = bots.first(where: { $0.id == bot }) else { return true }
    return !state.enabled || (node == .retro && store.retro?.schedule == "off")
}

func workflowProviderName(_ provider: String) -> String {
    switch provider {
    case "claude": "Claude"
    case "codex": "Codex"
    case "agy": "Antigravity"
    case "opencode": "OpenCode"
    case "unknown": "Unknown"
    default: provider
    }
}

func workflowDay(_ time: Double) -> String {
    let date = Date(timeIntervalSince1970: time)
    if Calendar.current.isDateInToday(date) { return "today " + date.formatted(date: .omitted, time: .shortened) }
    if Date().timeIntervalSince(date) < 6 * 86400 { return date.formatted(.dateTime.weekday(.abbreviated)) }
    return date.formatted(date: .abbreviated, time: .omitted)
}

/// What the Workflow screen asks the main window to do.
struct WorkflowActions {
    var openStream: (Stream) -> Void = { _ in }
    var openBot: (String) -> Void = { _ in }
    var newWorkstream: () -> Void = {}
    var newQuestion: () -> Void = {}
}

extension Notification.Name {
    /// Asks the main window to show `WorkflowLink.pending`.
    static let openWorkflowNode = Notification.Name("MeridianOpenWorkflowNode")
}

/// Opens a Workflow node from elsewhere, such as Settings. The node waits here until a main window takes it,
/// so it still opens when the window had to be created first and missed the notification.
@MainActor enum WorkflowLink {
    private(set) static var pending: WorkflowNode?

    static func open(_ node: WorkflowNode) {
        pending = node
        NotificationCenter.default.post(name: .openWorkflowNode, object: nil)
    }

    static func take() -> WorkflowNode? {
        defer { pending = nil }
        return pending
    }
}

/// The sidebar's Workflow row, above Bots, with the headline score as its subtitle.
struct WorkflowSidebarRow: View {
    @ObservedObject var store: WorkflowStore
    let selected: Bool
    let open: () -> Void

    var body: some View {
        Button(action: open) {
            HStack(spacing: 6) {
                Image(systemName: "point.3.connected.trianglepath.dotted")
                    .foregroundStyle(selected ? Color.accentColor : .secondary)
                    .frame(width: 16)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Workflow").fontWeight(.medium).lineLimit(1)
                    Text(store.headline ?? " ").font(.caption).foregroundStyle(.secondary).lineLimit(1)
                }
                Spacer(minLength: 0)
                if let pending = store.retro?.pending.count, pending > 0 {
                    Text("\(pending)").font(.caption2.weight(.semibold)).monospacedDigit().foregroundStyle(.white)
                        .padding(.horizontal, 5).padding(.vertical, 1)
                        .background(Color.purple, in: Capsule())
                        .accessibilityLabel("\(pending) Retro proposals")
                }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .padding(.trailing, 4).padding(.vertical, 4)
        .background(selected ? Color.primary.opacity(0.08) : .clear, in: RoundedRectangle(cornerRadius: 8))
        .accessibilityValue(store.headline ?? "")
        .help(store.headline.map { "Workflow · \($0) in the last 30 days" } ?? "Workflow")
    }
}
