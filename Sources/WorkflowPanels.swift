import AppKit
import SwiftUI

/// The right-hand panel for a Workflow node: its settings first, then its numbers.
struct WorkflowPanel: View {
    let node: WorkflowNode
    @ObservedObject var store: WorkflowStore
    @ObservedObject var manager: ManagerStore
    let streams: [Stream]
    let actions: WorkflowActions
    let select: (WorkflowNode) -> Void

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 3) {
                    Text(node.title).font(.headline)
                    Text(subtitle).font(.callout).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                content
            }
            .padding(14)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private var subtitle: String {
        switch node {
        case .newWorkstream: "Workstreams you start yourself with ⌘N."
        case .scout: "Watches GitHub and Linear and routes feedback to the right workstream."
        case .reviewBuddy: "Starts a workstream when someone requests your review on a pull request."
        case .implement: "Claude or Codex agents do the work and hand it to review."
        case .review: "Runs on every implementation handoff."
        case .merged: "Workstreams whose pull requests merged."
        case .askQuestion: "Questions about a codebase, answered without changing it."
        case .researcher: "A read-only agent that answers questions. It never triggers a review."
        case .answered: "Questions the Researcher completed."
        case .retro: "Reads review findings and blockers, and proposes rule and Reviewer changes for you to approve."
        case .standingRules: "Each project's rules. Agents and reviewers receive them."
        }
    }

    @ViewBuilder private var content: some View {
        let s = store.summary
        switch node {
        case .newWorkstream:
            Button("New workstream…", action: actions.newWorkstream)
            numbers { WorkflowStat("Started by hand", s?.intake.manual) }
        case .scout:
            BotSwitchRow(node: node, manager: manager, label: "Watch GitHub and Linear")
            numbers {
                WorkflowStat("Workstreams opened", s?.intake.scout)
                WorkflowStat("Workstreams resumed", s?.scout?.resumed)
                WorkflowStat("Feedback delivered", s?.scout?.delivered)
            }
        case .reviewBuddy:
            BotSwitchRow(node: node, manager: manager, label: "Watch review requests")
            ReviewRequestsEditor(store: store, drafts: store.drafts)
            numbers { WorkflowStat("Review workstreams started", s?.intake.reviewBuddy) }
        case .implement:
            Text("No settings in this version.").font(.callout).foregroundStyle(.secondary)
            numbers {
                WorkflowStat("Handoffs to review", s?.implement.handoffs)
                BucketRows(title: "By provider", buckets: s?.implement.byProvider ?? [:], name: workflowProviderName)
                BucketRows(title: "By model", buckets: s?.implement.byModel ?? [:], name: { $0 == "unknown" ? "Unknown model" : $0 })
            }
        case .review:
            ReviewSettingsEditor(store: store, drafts: store.drafts)
            numbers {
                if let review = s?.review {
                    WorkflowStat("Reviews", review.rounds)
                    if let rate = review.firstPassRate {
                        WorkflowStat("Passed first review", "\(review.firstPass) of \(review.episodes)")
                        ThinMeter(fraction: rate, color: .green)
                        WorkflowStat("Rounds to pass, on average",
                                     review.roundsToPass.formatted(.number.precision(.fractionLength(0...2))))
                    } else {
                        Text("No reviews yet").font(.callout).foregroundStyle(.secondary)
                    }
                    WorkflowStat("Changes requested", review.changesRequested)
                    WorkflowStat("Reviewers disagreed", review.disagreements)
                    if review.incomplete > 0 { WorkflowStat("Incomplete reviews", review.incomplete) }
                }
            }
            Button("Open in Reviewer") { actions.openBot("reviewer") }
        case .merged:
            numbers {
                WorkflowStat("Workstreams merged", s?.merged)
                Text("Counts pull requests you authored, since Meridian began recording merges.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        case .askQuestion:
            Button("Ask a question…", action: actions.newQuestion)
            QuestionAgentPicker(store: store)
            numbers { WorkflowStat("Questions asked", s?.questions.asked) }
        case .researcher:
            ResearcherInstructionsEditor(store: store, drafts: store.drafts)
            numbers {
                WorkflowStat("Questions answered", s?.questions.answered)
                WorkflowStat("Built from an answer", s?.questions.built)
            }
        case .answered:
            Text("Build this, in a question's details, starts a linked workstream from the answer and completes the question.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            numbers {
                WorkflowStat("Questions completed", s?.questions.answered)
                WorkflowStat("Built from an answer", s?.questions.built)
            }
        case .retro:
            RetroSettingsEditor(store: store, manager: manager, showProposals: { select(.standingRules) })
        case .standingRules:
            StandingRulesPanel(store: store, streams: streams, actions: actions)
        }
    }

    private func numbers<Content: View>(@ViewBuilder _ rows: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            SectionLabel(store.period.caption + (projectLabel.map { " · " + $0 } ?? ""))
            rows()
        }
    }

    private var projectLabel: String? {
        guard store.project != "all" else { return nil }
        return store.summary?.projects.first { $0.key == store.project }?.label
            ?? URL(fileURLWithPath: store.project).lastPathComponent
    }
}

struct WorkflowStat: View {
    let title: String
    let value: String

    init(_ title: String, _ value: Int?) { self.title = title; self.value = value.map(String.init) ?? "–" }
    init(_ title: String, _ value: String) { self.title = title; self.value = value }

    var body: some View {
        HStack {
            Text(title)
            Spacer(minLength: 8)
            Text(value).fontWeight(.semibold).monospacedDigit()
        }
        .font(.callout)
        .accessibilityElement(children: .combine)
    }
}

private struct BucketRows: View {
    let title: String
    let buckets: [String: WorkflowSummary.Bucket]
    let name: (String) -> String

    var body: some View {
        if !buckets.isEmpty {
            Text(title).font(.caption).foregroundStyle(.secondary).padding(.top, 4)
            ForEach(buckets.sorted { ($0.value.episodes, $1.key) > ($1.value.episodes, $0.key) }, id: \.key) { key, bucket in
                WorkflowStat(name(key), "\(bucket.episodes) · \(Int(((bucket.rate ?? 0) * 100).rounded()))% first pass")
            }
        }
    }
}

/// The node's bot switch, shared with the sidebar's.
private struct BotSwitchRow: View {
    let node: WorkflowNode
    @ObservedObject var manager: ManagerStore
    let label: String

    var body: some View {
        if let id = node.bot, let bot = manager.state?.bots.first(where: { $0.id == id }) {
            HStack {
                Text(label)
                Spacer()
                BotEnabledToggle(store: manager, bot: bot).labelsHidden().toggleStyle(.switch).controlSize(.small)
            }
            if let error = manager.failures[id] { PanelError(error) }
        } else if manager.state != nil {
            Text("\(node.title) was removed from Bots.").font(.callout).foregroundStyle(.secondary)
        }
    }
}

struct PanelError: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Label(text, systemImage: "exclamationmark.triangle.fill")
            .font(.callout).foregroundStyle(.red).textSelection(.enabled)
            .fixedSize(horizontal: false, vertical: true)
    }
}

// MARK: Questions

/// The agent a new question starts with, unless the owner picks another in the sheet.
private struct QuestionAgentPicker: View {
    @ObservedObject var store: WorkflowStore
    @State private var saving = false
    @State private var error: String?

    var body: some View {
        if let settings = store.researcher {
            VStack(alignment: .leading, spacing: 6) {
                Picker("Default agent", selection: Binding(get: { settings.questionProvider }, set: { value in
                    Task {
                        saving = true
                        defer { saving = false }
                        do { try await store.saveResearcher(.init(questionProvider: value)); error = nil }
                        catch { self.error = WorkflowStore.message(error) }
                    }
                })) {
                    Text("Claude").tag("claude")
                    Text("Codex").tag("codex")
                }
                .disabled(saving)
                Text("Questions run read-only in the folder itself, with no worktree and no review.")
                    .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                if let error { PanelError(error) }
            }
        }
    }
}

private struct ResearcherInstructionsEditor: View {
    @ObservedObject var store: WorkflowStore
    @ObservedObject var drafts: WorkflowDrafts
    @State private var saving = false
    @State private var error: String?
    @State private var restoring = false

    var body: some View {
        if let settings = store.researcher {
            VStack(alignment: .leading, spacing: 8) {
                SectionLabel("Instructions")
                TextEditor(text: Binding(get: { drafts.researcher.shown(settings.researcherPrompt) },
                                         set: { drafts.researcher.type($0, current: settings.researcherPrompt) }))
                    .font(.callout)
                    .frame(minHeight: 140, maxHeight: 260)
                    .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(.quaternary))
                    .accessibilityLabel("Researcher instructions")
                Text("New questions start with these instructions and the project's standing rules.")
                    .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                HStack {
                    if let change = drafts.researcher.change(settings.researcherPrompt) {
                        Button("Revert") { drafts.researcher.clear() }
                        Button("Save instructions") { save(change.text) }
                            .buttonStyle(.borderedProminent)
                            .disabled(change.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    } else {
                        // An empty prompt is the bridge's way back to the built-in instructions.
                        Button("Restore default…") { restoring = true }
                    }
                }
                .controlSize(.small).disabled(saving)
                if let error { PanelError(error) }
            }
            .confirmationDialog("Restore the default Researcher instructions?", isPresented: $restoring) {
                Button("Restore Default", role: .destructive) { save("") }
            } message: {
                Text("Your edited instructions are replaced. New questions start with the built-in text.")
            }
        }
    }

    private func save(_ text: String) {
        Task {
            saving = true
            defer { saving = false }
            do {
                try await store.saveResearcher(.init(researcherPrompt: text))
                drafts.researcher.clear()
                error = nil
            } catch { self.error = WorkflowStore.message(error) }
        }
    }
}

// MARK: Review

private struct ReviewSettingsEditor: View {
    @ObservedObject var store: WorkflowStore
    @ObservedObject var drafts: WorkflowDrafts
    @State private var saving = false
    @State private var error: String?

    var body: some View {
        if let settings = store.reviewer {
            VStack(alignment: .leading, spacing: 8) {
                SectionLabel("Reviewers")
                ForEach([("claude", "Fable reviewer"), ("codex", "Codex reviewer")], id: \.0) { provider, name in
                    let on = settings.enabled.contains(provider)
                    HStack {
                        Text(name)
                        Spacer()
                        Toggle(name, isOn: Binding(get: { on }, set: { value in
                            let enabled = ["claude", "codex"].filter { $0 == provider ? value : settings.enabled.contains($0) }
                            save(ReviewerSettingsPayload(enabled: enabled))
                        }))
                        .labelsHidden().toggleStyle(.switch).controlSize(.small)
                        // At least one reviewer stays on.
                        .disabled(saving || (on && settings.enabled.count == 1))
                    }
                    .help(on && settings.enabled.count == 1 ? "Keep at least one reviewer on." : name)
                }
                SectionLabel("Instructions").padding(.top, 6)
                TextEditor(text: Binding(get: { drafts.reviewer.shown(settings.instructions) },
                                         set: { drafts.reviewer.type($0, current: settings.instructions) }))
                    .font(.callout)
                    .frame(minHeight: 140, maxHeight: 260)
                    .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(.quaternary))
                    .accessibilityLabel("Reviewer instructions")
                Text("Both reviewers receive these instructions, then the project's standing rules, on the next handoff.")
                    .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                if let change = drafts.reviewer.change(settings.instructions) {
                    HStack {
                        Button("Revert") { drafts.reviewer.clear() }
                        Button("Save instructions") {
                            save(ReviewerSettingsPayload(instructions: change.text, previousInstructions: change.previous),
                                 clearDraft: true)
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(change.text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                    .controlSize(.small).disabled(saving)
                }
                if let error { PanelError(error) }
            }
        }
    }

    private func save(_ payload: ReviewerSettingsPayload, clearDraft: Bool = false) {
        Task {
            saving = true
            defer { saving = false }
            do {
                try await store.saveReviewer(payload)
                error = nil
                if clearDraft { drafts.reviewer.clear() }
            } catch { self.error = WorkflowStore.message(error) }
        }
    }
}

// MARK: Review buddy

private struct ReviewRequestsEditor: View {
    @ObservedObject var store: WorkflowStore
    @ObservedObject var drafts: WorkflowDrafts
    @State private var saving = false
    @State private var error: String?
    @State private var saved = false

    var body: some View {
        if let settings = store.requests {
            let draft = drafts.requests ?? ReviewRequestsDraft(settings)
            VStack(alignment: .leading, spacing: 8) {
                SectionLabel("Repositories and checkouts")
                Text("A review request in a repository starts a workstream in its local checkout.")
                    .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                ForEach(draft.rows) { row in
                    VStack(alignment: .leading, spacing: 4) {
                        HStack {
                            TextField("owner/name", text: binding(row, \.repo, draft)).textFieldStyle(.roundedBorder)
                            Button { update(draft) { $0.rows.removeAll { $0.id == row.id } } } label: { Image(systemName: "minus.circle") }
                                .buttonStyle(.borderless).accessibilityLabel("Remove \(row.repo)").help("Remove")
                        }
                        HStack {
                            TextField("Checkout folder", text: binding(row, \.folder, draft)).textFieldStyle(.roundedBorder)
                            Button("Choose…") { choose(row, draft) }.controlSize(.small)
                        }
                    }
                    .padding(.bottom, 4)
                }
                Button { update(draft) { $0.rows.append(ReviewRequestRow(repo: "", folder: "")) } } label: {
                    Label("Add repository", systemImage: "plus")
                }
                .buttonStyle(.borderless)
                Toggle("Watch only these GitHub repositories",
                       isOn: Binding(get: { draft.limit }, set: { value in update(draft) { $0.limit = value } }))
                    .toggleStyle(.checkbox)
                if draft.limit {
                    TextField("owner/name, one per line",
                              text: Binding(get: { draft.scope }, set: { value in update(draft) { $0.scope = value } }),
                              axis: .vertical)
                        .lineLimit(2...6).textFieldStyle(.roundedBorder)
                    Text("Scout and Review buddy ignore other repositories.").font(.caption).foregroundStyle(.secondary)
                }
                HStack {
                    if drafts.requests != nil {
                        Button("Revert") { drafts.requests = nil }
                    }
                    Button("Save") { save(draft) }.buttonStyle(.borderedProminent).disabled(saving)
                    if saved { Text("Saved").font(.caption).foregroundStyle(.secondary) }
                }
                .controlSize(.small)
                if let error { PanelError(error) }
            }
        }
    }

    /// Edits start a draft from what is on screen, so the panel can close and reopen without losing them.
    private func update(_ draft: ReviewRequestsDraft, _ change: (inout ReviewRequestsDraft) -> Void) {
        var updated = draft
        change(&updated)
        drafts.requests = updated
        saved = false
    }

    private func binding(_ row: ReviewRequestRow, _ field: WritableKeyPath<ReviewRequestRow, String>,
                         _ draft: ReviewRequestsDraft) -> Binding<String> {
        Binding(get: { row[keyPath: field] }, set: { value in
            update(draft) { updated in
                if let index = updated.rows.firstIndex(where: { $0.id == row.id }) { updated.rows[index][keyPath: field] = value }
            }
        })
    }

    private func choose(_ row: ReviewRequestRow, _ draft: ReviewRequestsDraft) {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.prompt = "Choose checkout"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        binding(row, \.folder, draft).wrappedValue = url.path
    }

    private func save(_ draft: ReviewRequestsDraft) {
        let map = Dictionary(draft.rows.filter { !$0.repo.trimmingCharacters(in: .whitespaces).isEmpty }
            .map { ($0.repo.trimmingCharacters(in: .whitespaces), $0.folder.trimmingCharacters(in: .whitespaces)) },
                             uniquingKeysWith: { _, last in last })
        let repositories = draft.scope.split(whereSeparator: { $0.isNewline || $0 == "," })
            .map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        Task {
            saving = true
            defer { saving = false }
            do {
                try await store.saveRequests(ReviewRequestSettings(githubRepositories: draft.limit ? repositories : nil,
                                                                   reviewRequests: map))
                error = nil
                saved = true
                drafts.requests = nil
            } catch { self.error = WorkflowStore.message(error) }
        }
    }
}

// MARK: Retro

private struct RetroSettingsEditor: View {
    @ObservedObject var store: WorkflowStore
    @ObservedObject var manager: ManagerStore
    let showProposals: () -> Void
    @State private var error: String?
    @State private var saving = false

    var body: some View {
        if let retro = store.retro {
            VStack(alignment: .leading, spacing: 10) {
                BotSwitchRow(node: .retro, manager: manager, label: "Run Retro")
                Picker("Schedule", selection: Binding(get: { retro.schedule }, set: { save(RetroSettingsPayload(schedule: $0)) })) {
                    Text("Weekly").tag("weekly")
                    Text("Daily").tag("daily")
                    Text("Off").tag("off")
                }
                .disabled(saving)
                Stepper(value: Binding(get: { retro.threshold }, set: { save(RetroSettingsPayload(threshold: $0)) }), in: 1...100) {
                    Text("Run early after \(retro.threshold) change request\(retro.threshold == 1 ? "" : "s")")
                }
                .disabled(saving)
                .help("Retro runs before its schedule once this many review rounds requested changes.")
                HStack {
                    let running = manager.running.contains("retro")
                    // The switch above writes through ManagerStore, so read it there rather than wait for retro-state.
                    let canRun = retroRunNowEnabled(running: running, switchPending: manager.pendingEnabled["retro"] != nil,
                                                    botEnabled: manager.state?.bots.first(where: { $0.id == "retro" })?.enabled,
                                                    retroEnabled: retro.enabled)
                    Button(running ? "Running…" : "Run now") {
                        Task {
                            await manager.runBot("retro", manual: true)
                            await store.refreshRetro()
                            try? await store.refreshRules()
                        }
                    }
                    .disabled(!canRun)
                    .help(canRun || running ? "Run Retro now" : "Turn Retro on to run it")
                    if running { ProgressView().controlSize(.small) }
                }
                if !retro.error.isEmpty { PanelError(retro.error) }
                if let failure = manager.failures["retro"], failure != retro.error { PanelError(failure) }
                if let error { PanelError(error) }
                VStack(alignment: .leading, spacing: 6) {
                    SectionLabel("Proposals")
                    WorkflowStat("Last run", retro.lastRun.map(workflowDay) ?? "Never")
                    WorkflowStat("Proposed", retro.counts.proposed)
                    WorkflowStat("Accepted", retro.counts.accepted)
                    WorkflowStat("Rejected", retro.counts.rejected)
                    if !retro.pending.isEmpty {
                        Button("Review \(retro.pending.count) pending proposal\(retro.pending.count == 1 ? "" : "s")",
                               action: showProposals)
                            .buttonStyle(.borderedProminent).controlSize(.small).padding(.top, 4)
                    }
                }
            }
        }
    }

    private func save(_ payload: RetroSettingsPayload) {
        Task {
            saving = true
            defer { saving = false }
            do { try await store.saveRetro(payload); error = nil } catch { self.error = WorkflowStore.message(error) }
        }
    }
}

// MARK: Standing rules

private struct StandingRulesPanel: View {
    @ObservedObject var store: WorkflowStore
    let streams: [Stream]
    let actions: WorkflowActions

    var body: some View {
        let all = store.retro?.pending ?? []
        let pending = all.filter { $0.shown(in: store.project) }
        VStack(alignment: .leading, spacing: 16) {
            if pending.count < all.count {
                // The Manager card and the node badge count every project's proposals.
                let hidden = all.count - pending.count
                HStack {
                    Text("\(hidden) proposal\(hidden == 1 ? "" : "s") for other projects")
                        .font(.callout).foregroundStyle(.secondary)
                    Spacer()
                    Button("Show all projects") { store.project = "all" }.controlSize(.small)
                }
            }
            if !pending.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    SectionLabel("Proposed by Retro", count: pending.count)
                    ForEach(pending) { proposal in
                        ProposalCard(proposal: proposal, store: store, streams: streams, actions: actions, drafts: store.drafts)
                    }
                }
            }
            let count = store.rules.reduce(0) { $0 + $1.rules.count }
            WorkflowStat("Rules", count)
            if store.rules.isEmpty {
                Text("No project has standing rules yet.").font(.callout).foregroundStyle(.secondary)
            }
            ForEach(store.rules) { project in
                ProjectRulesEditor(project: project, store: store, drafts: store.drafts)
            }
        }
    }
}

/// Chooses when a rule applies. A rule that always applies shows only the menu.
private struct ScopeEditor: View {
    @Binding var draft: ScopeDraft

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Picker("Applies", selection: $draft.phase) {
                Text("Always").tag(RuleScope.Phase.always)
                Text("For certain files or commands").tag(RuleScope.Phase.tool)
                Text("At handoff").tag(RuleScope.Phase.handoff)
            }
            .pickerStyle(.menu).fixedSize()
            switch draft.phase {
            case .always: EmptyView()
            case .tool:
                patterns("Files", text: $draft.paths, prompt: "Sources/*.swift",
                         help: "Globs from the repository root, one per line. ** crosses folders.")
                patterns("Commands", text: $draft.commands, prompt: "git push",
                         help: "Regular expressions, one per line.")
                note("Agents get this rule once per session, when a tool call matches either list. "
                     + "With both empty, the first tool call brings it.")
            case .handoff:
                note("Agents get this rule once per session, when they hand off finished work.")
            }
        }
        .font(.caption).controlSize(.small)
    }

    private func patterns(_ title: String, text: Binding<String>, prompt: String, help: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).foregroundStyle(.secondary)
            TextEditor(text: text).font(.system(size: 11, design: .monospaced)).frame(height: 44)
                .overlay(alignment: .topLeading) {
                    if text.wrappedValue.isEmpty {
                        Text(prompt).font(.system(size: 11, design: .monospaced)).foregroundStyle(.tertiary)
                            .padding(.leading, 5).allowsHitTesting(false).accessibilityHidden(true)
                    }
                }
                .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(.quaternary))
                .help(help).accessibilityLabel(title).accessibilityHint(help)
        }
    }

    private func note(_ text: String) -> some View {
        Text(text).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
    }
}

private struct ProposalCard: View {
    let proposal: RetroProposal
    @ObservedObject var store: WorkflowStore
    let streams: [Stream]
    let actions: WorkflowActions
    @State private var busy = false
    @State private var error: String?
    @State private var reviewing = false
    @ObservedObject var drafts: WorkflowDrafts

    private var scope: Binding<ScopeDraft> {
        Binding(get: { drafts.proposals[proposal.id] ?? ScopeDraft(proposal.triggers) },
                set: { drafts.proposals[proposal.id] = $0 })
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(proposal.isRule ? "Rule for \(proposal.label)" : "Reviewer instructions change")
                .font(.caption).fontWeight(.semibold).foregroundStyle(.purple)
            if proposal.isRule {
                Text(proposal.text).font(.callout).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                ScopeEditor(draft: scope).disabled(busy)
            }
            if !proposal.rationale.isEmpty {
                Text(proposal.rationale).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            EvidenceLinks(evidence: proposal.evidence, streams: streams, actions: actions)
            HStack {
                if proposal.isRule {
                    Button("Save") { decide(true) }.buttonStyle(.borderedProminent)
                    Button("No") { decide(false) }
                } else {
                    Button("Review change…") { reviewing = true }.buttonStyle(.borderedProminent)
                }
                if busy { ProgressView().controlSize(.small) }
            }
            .controlSize(.small).disabled(busy)
            if let error { PanelError(error) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(10)
        .background(Color.purple.opacity(0.06), in: RoundedRectangle(cornerRadius: 8))
        .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Color.purple.opacity(0.25)))
        .sheet(isPresented: $reviewing) {
            ReviewerChangeSheet(proposal: proposal, current: store.reviewer?.instructions ?? proposal.base,
                                streams: streams, actions: actions, close: { reviewing = false }) { apply in
                try await store.decide(proposal, apply: apply, scope: nil)  // Reviewer instructions have none.
            }
        }
    }

    private func decide(_ apply: Bool) {
        Task {
            busy = true
            defer { busy = false }
            do { try await store.decide(proposal, apply: apply, scope: scope.wrappedValue.scope) } catch { self.error = WorkflowStore.message(error) }
        }
    }
}

/// The links behind a proposal: each opens its workstream, or the Reviewer overview when the workstream is gone.
private struct EvidenceLinks: View {
    let evidence: [RetroEvidence]
    let streams: [Stream]
    let actions: WorkflowActions

    var body: some View {
        if !evidence.isEmpty {
            VStack(alignment: .leading, spacing: 3) {
                ForEach(evidence, id: \.self) { item in
                    let stream = streams.first { $0.id == item.stream }
                    let suffix = item.kind == "success" ? " · passed review by round 2, merged"
                        : item.review > 0 ? " · review \(item.review)" : " · blocker"
                    Button {
                        if let stream { actions.openStream(stream) } else { actions.openBot("reviewer") }
                    } label: {
                        Label((stream?.title ?? item.stream) + suffix,
                              systemImage: stream == nil ? "checkmark.seal" : "arrow.up.forward.square")
                            .lineLimit(1)
                    }
                    .buttonStyle(.link).font(.caption)
                    .help(stream == nil ? "Open the Reviewer overview" : "Open \(stream?.title ?? item.stream)")
                }
            }
        }
    }
}

private struct ReviewerChangeSheet: View {
    let proposal: RetroProposal
    let current: String
    let streams: [Stream]
    let actions: WorkflowActions
    let close: () -> Void
    let decide: (Bool) async throws -> Void
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Change the Reviewer instructions?").font(.headline)
            if !proposal.rationale.isEmpty {
                Text(proposal.rationale).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            if current != proposal.base {
                Label("The instructions changed since Retro proposed this. Apply will be refused; run Retro again.",
                      systemImage: "exclamationmark.triangle").font(.callout).foregroundStyle(.orange)
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(LineDiff(from: proposal.base, to: proposal.text).lines.enumerated()), id: \.offset) { _, line in
                        Text((line.kind == .added ? "+ " : line.kind == .removed ? "− " : "  ") + line.text)
                            .font(.system(size: 11.5, design: .monospaced))
                            .foregroundStyle(line.kind == .same ? Color.secondary : Color.primary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.horizontal, 6).padding(.vertical, 1)
                            .background(line.kind == .added ? Color.green.opacity(0.15)
                                        : line.kind == .removed ? Color.red.opacity(0.15) : .clear)
                    }
                }
                .textSelection(.enabled)
            }
            .frame(minHeight: 200, maxHeight: 380)
            .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(.quaternary))
            EvidenceLinks(evidence: proposal.evidence, streams: streams,
                          actions: WorkflowActions(openStream: { stream in close(); actions.openStream(stream) },
                                                   openBot: { bot in close(); actions.openBot(bot) },
                                                   newWorkstream: actions.newWorkstream, newQuestion: actions.newQuestion))
            if let error { PanelError(error) }
            HStack {
                Button("Cancel", action: close).keyboardShortcut(.cancelAction)
                Spacer()
                Button("No") { run(false) }
                // No default action: a stray Return must not rewrite the Reviewer instructions.
                Button("Apply") { run(true) }.buttonStyle(.borderedProminent)
            }
            .disabled(busy)
        }
        .padding(20)
        .frame(width: 560)
    }

    private func run(_ apply: Bool) {
        Task {
            busy = true
            defer { busy = false }
            do { try await decide(apply); close() } catch { self.error = WorkflowStore.message(error) }
        }
    }
}

private struct ProjectRulesEditor: View {
    let project: ProjectRules
    @ObservedObject var store: WorkflowStore
    @ObservedObject var drafts: WorkflowDrafts
    @State private var busy = false

    /// The open edit or delete and its text, kept outside the view so closing the panel doesn't lose them.
    private var edit: RulesEdit {
        get { drafts.rules[project.project]?.edit ?? RulesEdit() }
        nonmutating set { drafts.rules[project.project, default: RuleDraft()].edit = newValue }
    }
    private var draft: Binding<String> {
        Binding(get: { drafts.rules[project.project]?.text ?? "" },
                set: { drafts.rules[project.project, default: RuleDraft()].text = $0 })
    }
    private var scope: Binding<ScopeDraft> {
        Binding(get: { drafts.rules[project.project]?.scope ?? ScopeDraft() },
                set: { drafts.rules[project.project, default: RuleDraft()].scope = $0 })
    }
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text(project.label).font(.system(size: 12, design: .monospaced)).help(project.project)
                Spacer()
                Text("\(project.rules.count)").font(.caption).monospacedDigit().foregroundStyle(.secondary)
            }
            if project.overLimit {
                Label("These rules exceed 8,000 characters. Agents and reviewers receive only the first 8,000 at once.",
                      systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if project.rules.isEmpty {
                Text("No rules yet.").font(.caption).foregroundStyle(.secondary)
            }
            ForEach(Array(project.rules.enumerated()), id: \.offset) { index, rule in
                if edit.editing == index {
                    TextEditor(text: draft).font(.callout).frame(minHeight: 70, maxHeight: 180)
                        .overlay(RoundedRectangle(cornerRadius: 4).strokeBorder(.quaternary))
                        .accessibilityLabel("Rule text")
                    ScopeEditor(draft: scope)
                    HStack {
                        Button("Cancel") { edit.endEdit() }
                        Button("Save") {
                            if let change = edit.edited(draft.wrappedValue, scope: scope.wrappedValue.scope) { save(change) { edit.endEdit() } }
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(draft.wrappedValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                    .controlSize(.small)
                } else {
                    HStack(alignment: .top, spacing: 6) {
                        VStack(alignment: .leading, spacing: 4) {
                            Text(rule.text).font(.callout).textSelection(.enabled)
                            if let scope = rule.scope {
                                Label(scope.summary, systemImage: scope.phase == .handoff ? "flag.checkered" : "scope")
                                    .font(.caption).foregroundStyle(.secondary).help("Agents get this rule only then")
                            }
                        }
                        .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 4)
                        Button {
                            draft.wrappedValue = rule.text
                            scope.wrappedValue = ScopeDraft(rule.scope)
                            edit.beginEdit(index, rules: project.rules)
                        } label: { Image(systemName: "pencil") }
                            .accessibilityLabel("Edit rule").help("Edit")
                        Button { edit.beginDelete(index, rules: project.rules) } label: { Image(systemName: "trash") }
                            .accessibilityLabel("Delete rule").help("Delete")
                    }
                    // One change at a time: finish or cancel the open edit first.
                    .disabled(!edit.idle)
                    .buttonStyle(.borderless)
                    .padding(8)
                    .card(radius: 7)
                }
            }
            if let error { PanelError(error) }
        }
        .disabled(busy)
        .onChange(of: project.rules.count, initial: true) { _, count in
            if edit.editing.map({ $0 >= count }) == true || edit.deleting.map({ $0 >= count }) == true { edit.fit(count) }
        }
        .confirmationDialog("Delete this rule?", isPresented: Binding(get: { edit.deleting != nil },
                                                                      set: { if !$0 { edit.endDelete() } })) {
            Button("Delete", role: .destructive) {
                if let change = edit.deleted() { save(change) {} }
                edit.endDelete()
            }
        } message: {
            Text("Agents and reviewers in \(project.label) stop receiving it.")
        }
    }

    private func save(_ change: (rules: [StandingRule], previous: [StandingRule]), done: @escaping () -> Void) {
        Task {
            busy = true
            defer { busy = false }
            do {
                try await store.saveRules(project.project, rules: change.rules, previous: change.previous)
                done()
                error = nil
            } catch { self.error = WorkflowStore.message(error) }
        }
    }
}
