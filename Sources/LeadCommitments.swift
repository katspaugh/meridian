import SwiftUI

/// What Lead owns in one workstream: a row of `lead.commitments` in `lead.py`.
struct LeadCommitment: Decodable, Identifiable {
    let stream, project, subject, outcome: String
    let waitingOn, waitingFor, nextStep: String
    let checkAt: Double?
    let holder, hold, state, result: String
    let updated: Double
    var id: String { stream }

    var isDropped: Bool { state == "dropped" || holder == "dropped" }

    /// Who the row's menu can hand it to. A done row has nothing to hand over, and a dropped one can only come back.
    var holderChoices: [LeadHolder] {
        state == "done" ? [] : isDropped ? [.lead] : [holder == "owner" ? .lead : .owner, .dropped]
    }
}

extension LeadCommitment {
    private enum CodingKeys: String, CodingKey {
        case stream, project, subject, outcome, waitingOn, waitingFor, nextStep, checkAt, holder, hold, state, result, updated
    }

    /// manager-state is decoded as a whole, so an empty or odd field in one row must not blank every bot.
    init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        func text(_ key: CodingKeys) -> String { (try? container.decodeIfPresent(String.self, forKey: key)) ?? "" }
        func time(_ key: CodingKeys) -> Double? { (try? container.decodeIfPresent(Double.self, forKey: key)) ?? nil }
        stream = text(.stream)
        project = text(.project)
        subject = text(.subject)
        outcome = text(.outcome)
        waitingOn = text(.waitingOn)
        waitingFor = text(.waitingFor)
        nextStep = text(.nextStep)
        checkAt = time(.checkAt)
        holder = text(.holder)
        hold = text(.hold)
        state = text(.state)
        result = text(.result)
        updated = time(.updated) ?? 0
    }
}

/// The values the bridge command `lead-holder` takes.
enum LeadHolder: String {
    case lead, owner, dropped

    var label: String {
        switch self {
        case .lead: "Give back to Lead"
        case .owner: "I’ll take it"
        case .dropped: "Drop"
        }
    }
}

/// One line of the list: a commitment with Lead's open questions about it, or a question without a commitment.
struct LeadRow: Identifiable {
    let commitment: LeadCommitment?
    /// Oldest first.
    let asks: [ManagerAsk]

    var stream: String { commitment?.stream ?? asks.first?.stream ?? "" }
    /// No workstream id has a colon, so a question without a commitment never shares a row's id.
    var id: String { commitment?.id ?? "ask:\(asks.first?.id ?? 0)" }

    /// "PR 2771" when the commitment is about a pull request.
    var pullRequest: String? {
        guard let parts = commitment.flatMap({ URL(string: $0.subject) })?.pathComponents,
              let pull = parts.firstIndex(of: "pull"), parts.indices.contains(pull + 1) else { return nil }
        return "PR " + parts[pull + 1]
    }

    var detail: String {
        if let ask = asks.first { return ask.summary }
        guard let commitment else { return "" }
        if commitment.state == "done" || commitment.isDropped { return commitment.result.isEmpty ? commitment.outcome : commitment.result }
        return commitment.waitingFor.isEmpty ? commitment.nextStep : commitment.waitingFor
    }

    func timing(now: Date, calendar: Calendar = .current) -> String {
        func days(from start: Date, to end: Date) -> Int {
            calendar.dateComponents([.day], from: calendar.startOfDay(for: start), to: calendar.startOfDay(for: end)).day ?? 0
        }
        func ago(_ time: Double) -> String {
            switch days(from: Date(timeIntervalSince1970: time), to: now) {
            case ...0: "today"
            case 1: "yesterday"
            case let count: "\(count) days ago"
            }
        }
        if let ask = asks.first { return "asked " + ago(ask.time) }
        guard let commitment else { return "" }
        if commitment.state == "done" || commitment.isDropped { return ago(commitment.updated) }
        if commitment.holder == "owner" { return "yours" }  // Lead does not look at it again.
        guard let time = commitment.checkAt else { return "" }
        let check = Date(timeIntervalSince1970: time)
        guard check > now else { return "next look due" }
        let style = Date.FormatStyle(locale: calendar.locale ?? .current, calendar: calendar, timeZone: calendar.timeZone)
        let format = switch days(from: now, to: check) {
        case 0: style.hour().minute()
        case 1...6: style.weekday(.abbreviated)
        default: style.day().month(.abbreviated)
        }
        return "next look " + check.formatted(format)
    }
}

/// The list's four parts. `closed` holds what is done, and what the owner dropped, so that a drop can be undone.
struct LeadGroups {
    let needsYou, onIt, waiting, closed: [LeadRow]

    init(commitments: [LeadCommitment], asks: [ManagerAsk], now: Date) {
        let asks = asks.filter { $0.bot == "manager" }.sorted { ($0.time, $0.id) < ($1.time, $1.id) }
        // Without its workstream a row can be neither opened nor handed over.
        let named = commitments.filter { !$0.stream.isEmpty }
        let shown = named.filter { !$0.isDropped }
        let rows = shown.map { commitment in
            LeadRow(commitment: commitment, asks: asks.filter { $0.stream == commitment.stream })
        }
        // The list replaces the question cards, so a question always has a row, even about a dropped commitment.
        let known = Set(shown.map(\.stream))
        let asked = rows.filter { !$0.asks.isEmpty }
            + asks.filter { !known.contains($0.stream) }.map { LeadRow(commitment: nil, asks: [$0]) }

        let quiet = rows.filter { $0.asks.isEmpty }
        let open = quiet.filter { $0.commitment?.state != "done" }
            .sorted { ($0.commitment?.checkAt ?? .infinity) < ($1.commitment?.checkAt ?? .infinity) }
        func isOwners(_ row: LeadRow) -> Bool { row.commitment?.waitingOn == "owner" || row.commitment?.holder == "owner" }
        func isOthers(_ row: LeadRow) -> Bool { ["reviewer", "other"].contains(row.commitment?.waitingOn) }

        needsYou = asked.sorted { ($0.asks[0].time, $0.asks[0].id) < ($1.asks[0].time, $1.asks[0].id) } + open.filter(isOwners)
        waiting = open.filter { !isOwners($0) && isOthers($0) }
        onIt = open.filter { !isOwners($0) && !isOthers($0) }
        let week = now.timeIntervalSince1970 - 7 * 86_400
        let dropped = named.filter(\.isDropped).map { LeadRow(commitment: $0, asks: []) }
        // The bridge sends a dropped row for as long as its workstream is active.
        closed = (quiet.filter { $0.commitment?.state == "done" && ($0.commitment?.updated ?? 0) >= week } + dropped)
            .sorted { ($0.commitment?.updated ?? 0) > ($1.commitment?.updated ?? 0) }
    }

    /// The workstreams whose row tells the owner to act. A row the owner merely took does not.
    var ownerActs: Set<String> {
        Set(needsYou.filter { !$0.asks.isEmpty || $0.commitment?.waitingOn == "owner" }.map(\.stream))
    }
}

/// How a bot's panel shows its questions: in Lead's list, when the bridge keeps a ledger, and otherwise as cards.
enum ManagerQuestions {
    case list(LeadGroups), cards([ManagerAsk])

    init(bot: String, state: ManagerState?, now: Date) {
        let asks = state?.asks.filter { $0.bot == bot } ?? []
        if bot == "manager", let commitments = state?.commitments {
            self = .list(LeadGroups(commitments: commitments, asks: asks, now: now))
        } else {
            self = .cards(asks)
        }
    }

    /// Blocked tasks that wait for the owner, except where a row or card already tells them to act.
    func otherBlockers(in streams: [Stream]) -> [(stream: Stream, task: BeadsTask)] {
        let covered = switch self {
        case let .list(groups): groups.ownerActs
        case let .cards(asks): Set(asks.map(\.stream))
        }
        return streams.filter { $0.state != "Done" && !covered.contains($0.id) }.flatMap { stream in
            stream.tasks.filter { $0.needsOwner }.map { (stream: stream, task: $0) }
        }
    }
}

/// Lead's commitments beside Home Chat. A row with a question unfolds to its card; other rows open their workstream.
struct LeadCommitmentsList<Card: View>: View {
    let groups: LeadGroups
    let streams: [Stream]
    var now = Date()
    /// The rows whose question is unfolded.
    @Binding var unfolded: Set<String>
    @Binding var showsDone: Bool
    let openStream: (Stream) -> Void
    let setHolder: (LeadHolder, String) -> Void
    @ViewBuilder let card: (ManagerAsk) -> Card

    var body: some View {
        VStack(alignment: .leading, spacing: 18) {
            section("Needs you", groups.needsYou)
            section("Lead is on it", groups.onIt)
            section("Waiting on others", groups.waiting)
            if !groups.closed.isEmpty {
                DisclosureGroup(isExpanded: $showsDone) {
                    rows(groups.closed).padding(.top, 8)
                } label: {
                    SectionLabel("Closed", count: groups.closed.count)
                }
                .padding(.horizontal, 4)
            }
        }
    }

    @ViewBuilder private func section(_ title: String, _ rows: [LeadRow]) -> some View {
        if !rows.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                SectionLabel(title, count: rows.count)
                self.rows(rows)
            }
            .padding(.horizontal, 4)
        }
    }

    private func rows(_ rows: [LeadRow]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(rows) { row($0) }
        }
    }

    private func row(_ row: LeadRow) -> some View {
        let stream = streams.first { $0.id == row.stream }
        let isUnfolded = unfolded.contains(row.id) && !row.asks.isEmpty
        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Button {
                    if !row.asks.isEmpty {
                        if isUnfolded { unfolded.remove(row.id) } else { unfolded.insert(row.id) }
                    } else if let stream { openStream(stream) }
                } label: {
                    label(row, title: stream?.title ?? row.stream, isUnfolded: isUnfolded)
                }
                .buttonStyle(.plain)
                .disabled(row.asks.isEmpty && stream == nil)
                .help([stream?.title, row.commitment?.outcome].compactMap { $0 }.joined(separator: "\n"))
                .accessibilityHint(row.asks.isEmpty ? "Opens the workstream" : isUnfolded ? "Hides the question" : "Shows the question")
                if stream != nil || row.commitment?.holderChoices.isEmpty == false {
                    Menu { menu(row, stream: stream) } label: { Image(systemName: "ellipsis") }
                        .menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).fixedSize()
                        .foregroundStyle(.secondary)
                        .accessibilityLabel("Actions for \(stream?.title ?? row.stream)")
                }
            }
            .contextMenu { menu(row, stream: stream) }
            if isUnfolded { ForEach(row.asks) { card($0) } }
        }
    }

    private func label(_ row: LeadRow, title: String, isUnfolded: Bool) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                if let pull = row.pullRequest {
                    Text(pull).font(.system(size: 11.5, design: .monospaced)).foregroundStyle(.secondary).fixedSize()
                }
                Text(title.isEmpty ? "Question" : title).font(.callout).fontWeight(.medium).lineLimit(1).truncationMode(.tail)
                Spacer(minLength: 0)
                Text(row.timing(now: now)).font(.caption).foregroundStyle(.secondary).monospacedDigit().fixedSize()
                if !row.asks.isEmpty {
                    Image(systemName: "chevron.right").font(.system(size: 9, weight: .semibold)).foregroundStyle(.secondary)
                        .rotationEffect(.degrees(isUnfolded ? 90 : 0)).accessibilityHidden(true)
                }
            }
            if !isUnfolded, !row.detail.isEmpty {
                Text(row.detail).font(.callout).foregroundStyle(.secondary).lineLimit(2).multilineTextAlignment(.leading)
            }
            if let hold = row.commitment?.hold, !hold.isEmpty {
                Text("On hold: \(hold)").font(.caption).foregroundStyle(.orange).lineLimit(2).multilineTextAlignment(.leading)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
    }

    @ViewBuilder private func menu(_ row: LeadRow, stream: Stream?) -> some View {
        if let stream { Button("Open workstream") { openStream(stream) } }
        if let choices = row.commitment?.holderChoices, !choices.isEmpty {
            if stream != nil { Divider() }
            ForEach(choices, id: \.self) { choice in Button(choice.label) { setHolder(choice, row.stream) } }
        }
    }
}
