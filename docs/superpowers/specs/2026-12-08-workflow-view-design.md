# Workflow view: scores, Retro and Researcher

Date: 2026-12-08
Status: draft for owner approval

## Intent

Warp's "software factory" makes the agent workflow configurable and transparent. Meridian already runs most of
the same machinery: intake (⌘N, Scout, Review buddy), implementation agents, the Fable + Codex reviewer pair,
gates (Needs input, Blocked, Linear draft approval) and owner-approved standing rules. Today, though, the owner
cannot see that machinery as one process. They also cannot tell how well it works. Its settings are spread
across Settings, `bots.json`, `manager/config.json` and per-project rule files that can only be appended.

This project adds three things and ties them together visually:

1. **Scores.** Meridian measures how its workflow performs, starting from the review history it already keeps.
2. **Retro.** A bot reads review findings and blockers. It proposes changes to project standing rules and to
   the Reviewer instructions, and applies a change only after the owner approves it.
3. **Researcher.** A read-only "question" workstream answers questions about a codebase. It never edits files
   and never triggers a review.

Together they appear on a new **Workflow** screen. The screen is a native graph of the process, and each node
opens its settings and scores in the right-hand panel.

## Goals

- One screen shows the whole process as a graph: intake → work → review → done, the rework loop, the question
  branch, and the Retro → rules loop.
- Every node that has settings can be configured from its panel. No JSON editing is needed for anything this
  screen covers.
- Each node shows numbers for a selectable period (7 days / 30 days / All) and project (All / one project).
- Retro proposals are evidence-backed. Each one links to the reviews and workstreams it came from. Nothing is
  applied without the owner's explicit approval.
- A question can be turned into a build with one click. Doing so starts a new, linked workstream.

## Non-goals

- Any configuration stored in a repository. Everything lives in the user's Meridian data directory
  (`~/Library/Application Support/Meridian`, or `MERIDIAN_HOME`).
- User-defined stages, draggable nodes, custom edges, or semantic transitions (Warp "blueprints").
- New automatic intake triggers (Warp "automations").
- Cloud runners, sandboxes, secrets management, or team features.
- Benchmarks that replay past workstreams against other models.

## Anti-goals

These would make the project a failure even if it technically works:

- **Rebuilding the removed activity dashboard or Sprint board** (commits `f361088` and `34b932b`). The Workflow
  screen shows the process and aggregate numbers. It does not show lists of workstreams or a feed of
  activity. Drill-down goes to existing places, such as the Reviewer overview or a workstream.
- **Retro changing anything on its own.** Every change, whether a rule or a reviewer instruction, needs an
  owner click on the full text.
- **A Researcher session that can edit the codebase.**

## Approaches considered

| Approach | Trade-off | Decision |
| --- | --- | --- |
| **Native SwiftUI graph.** Fixed node layout, edges drawn with `Canvas`/`Path`, inspector panel built from existing components. Python returns one JSON summary. | Looks like the rest of the app, with dark mode and accessibility included, in a single stack. Edge routing is placed by hand, which is manageable because nodes are fixed. | **Chosen by the owner.** |
| Graph in an embedded WKWebView (HTML/SVG). | Faster to iterate on the graphics, but adds a second UI stack whose theme, fonts and clicks must be synced with SwiftUI. The panel would still be native. | Rejected. |
| Retro and scores without a graph (separate window or bot overview only). | Least work, but defeats the goal of seeing the process as a whole. | Rejected. |

Layout options shown to the owner:

- **(A) Graph in the main area with node settings on the right.** Chosen.
- (B) A vertical stage list like Pipeline.
- (C) A free-form blueprint canvas.

The mockup is at `/private/tmp/claude-501/s/567528984688/scratchpad/mockups/workflow-layout.html`. It is
temporary; option A is described below.

## Decisions made with the owner

- Adopt scores, Retro (self-improvement) and Researcher. Do not adopt factory-as-code or automations now.
- The workflow must be visual, configurable and transparent.
- Use layout A: a graph with an inspector-style node panel.
- Retro may propose changes to **both** project standing rules **and** the Reviewer instructions.
- A question that leads to code work becomes a **new, linked workstream** ("Build this"). It is not converted
  in place.
- Build natively in SwiftUI.
- Keep all storage local in the Meridian data directory.
- Researcher read-only is **enforced**, not just requested (see section 4).
- Project standing rules are **also given to the reviewers**, so the Standing rules → Review edge is real.

## Design

### 1. The Workflow screen

**Sidebar.** A **Workflow** row sits above **Bots**. Its subtitle shows the headline score, for example
"62% pass first review" for the last 30 days. The subtitle reads "No reviews yet" when there is no data.
Selecting the row shows the Workflow pane. This adds a third case to the `Pane` enum in `Meridian.swift`.

**Toolbar.** The title **Workflow**, plus two segmented filters:

- period: 7 days, 30 days (default), All;
- project: All projects, or a project from the sidebar's project grouping.

**Graph.** The nodes have fixed positions, as in mockup A:

| Branch | Nodes |
| --- | --- |
| Build | **New workstream**, **Scout**, **Review buddy** (intake) → **Implement** → **Review** → **Merged** |
| Rework loop | Edge Review → Implement labelled "Changes requested · N" |
| Question | **Ask a question** (intake) → **Researcher** → **Answered**. A dashed edge "Build this · N" runs from Answered to Implement. |
| Retro loop (dashed, purple) | Review → **Retro** (labelled "findings, blockers") → **Standing rules** → Implement and Review. The edge to Review means reviewers receive the project's standing rules (section 3). |

Each node card shows:

- a small uppercase kind label (Intake, Work, Review, Done, Retro, Rules);
- a title;
- one line of numbers.

Edges carry counts for the selected period where they are meaningful. Clicking a node selects it, using the
accent border, and opens its panel on the right. The `⌥⌘I` panel toggle works as it does for workstreams. A
node whose feature is turned off is drawn dimmed, for example Scout when paused.

**Node panel contents.** The panel shows settings first, then numbers. Every setting reads and writes local
storage.

| Node | Settings | Numbers |
| --- | --- | --- |
| New workstream | none (informational) | streams created by hand |
| Scout | on/off switch (same state as the sidebar switch) | streams opened or resumed by Scout, feedback delivered |
| Review buddy | on/off switch; editor for the repository → checkout map (`review_requests`) and `github_repositories` | review streams started |
| Implement | none in v1 | handoffs by provider and model; first-pass rate per provider and per model |
| Review | Fable and Codex reviewer switches (at least one must stay on); Reviewer instructions (moved here from Settings → Bots → Reviewer; Settings keeps a link) | reviews, first-pass rate, average rounds to pass, reviewer disagreements, link "Open in Reviewer" |
| Merged | none | streams whose linked PRs merged in the period |
| Ask a question | default agent for questions (Claude / Codex) | questions asked |
| Researcher | Researcher instructions (editable, with a default) | questions answered, "Build this" count |
| Answered | none | questions completed |
| Retro | on/off; schedule (Weekly default, Daily, Off); early-run threshold (default 5); **Run now** | last run, proposals made / accepted / rejected |
| Standing rules | per-project rule list with edit and delete; pending proposals with Apply / No | rule count, pending proposals badge |

### 2. Scores: definitions and data

**Definitions.** The builder must use these.

- **Review round.** One row in `workstream_reviews`. Its result for scoring is:
  - "Changes requested" if any reviewer requested changes, even when the other reviewer failed;
  - "Passed" if every reviewer passed;
  - otherwise incomplete (for example, Passed plus Failed).

  This intentionally differs from the inspector's `stage()`, which shows Incomplete whenever a reviewer
  failed. *(Builder-check call.)* Rounds whose findings went stale before delivery (`delivered=2`, shown as
  "Previous revision") still count as Changes requested: the reviewers did reject that revision. Incomplete
  rounds are excluded from rates and counted separately.
- **Episode.** The run of consecutive rounds for one `(stream, owner terminal)` pair, ending at the first
  Passed round. The next round after that starts a new episode.
- **First-pass rate.** Episodes whose first complete round Passed, divided by episodes with at least one
  complete round.
- **Rounds to pass.** The mean number of complete rounds in episodes that reached Passed.
- **Disagreement.** A complete round where one reviewer passed and the other requested changes.
- **Period.** Filters by the round's `created` time.
- **Project.** The standing-rules key everywhere: `repository`, then `sourceFolder`, then `folder`
  (`manager_store.project_key`). It is used for the toolbar filter, for score buckets and for the Standing rules
  panel. The filter labels each project by its folder name. This can differ from the sidebar grouping for streams
  started in a subfolder; that is accepted. *(Builder-check call.)*

**New data to record.**

- **Implementer provider and model on each round.** Add nullable `implementer_provider` and
  `implementer_model` columns to `workstream_reviews`, captured at handoff:
  - **Claude:** the `model` of the latest assistant message in the session transcript.
  - **Codex:** the model reported by the app-server thread or session.

  If the model cannot be determined, store the provider and leave the model null. Historical rows are counted
  by provider (from `workstream_terminals.provider` of the owner) with the model "unknown".
- **Reviewer model.** Already recorded: the worker writes the resolved model to `workstream_reviewers.model`.
  The placeholders `fable` / `Latest Codex` remain only on reviewers that failed early, and those count as
  "unknown".
- **Stream origin.** Add a stream metadata field `origin` with one of these values: `manual`, `scout`,
  `review_buddy`, `question`, `from_question`. Set it at creation by each creation path. Streams created
  before this change count as `manual`, except those listed in `review_streams`, which count as
  `review_buddy`.
- **Merged.** Today PR state lives only in Swift memory and has no merge time. Start persisting it:
  - add `mergedAt` to the PR details request;
  - record `(stream, PR url, merged_at)` in a new table when a merge is first observed.

  Only PRs authored by the connected GitHub user count, so Review buddy streams reviewing others' PRs are
  excluded. A stream counts once per period even if several of its PRs merged. History starts when recording
  starts; "All" means "since recording began". *(Builder-check call.)*
- **Blocker history.** Agents clear `blocked_reason` when they resume, so Beads keeps no history. Whenever
  Meridian observes a blocked task (it already reads tasks for the inspector and Manager), record
  `(stream, task id, blocked_reason, unblock_action, first_seen, last_seen)` in a new table. Retro reads this
  table. *(Builder-check call.)*

**Summary command.** A new bridge action, for example `streams.py workflow-summary --period 30d --project
<key|all>`, returns one JSON document. It contains:

- node counts and edge counts;
- score figures, both overall and per provider and model;
- the Retro state and pending proposals;
- the settings each panel needs.

The Swift side renders only this document and calls existing or new bridge actions to save settings. Refresh it
when the pane opens, when a filter changes, and on the app's existing refresh cadence.

### 3. Retro

**What it is.** A built-in bot named **Retro**. It appears under Bots with a switch and a calendar icon, as
scheduled bots do today. Its assessment runs in Hermes safe mode, the same way Manager and Scout
assessments run: Meridian prepares the input, Hermes returns a structured reply, and Meridian validates it.

**When it runs.**

- On its schedule: Weekly by default, measured from the last run. "After time away, run once if due" works as
  it does for other scheduled bots.
- Early, when the number of Changes-requested rounds since the last run reaches the threshold (default 5).
- On **Run now**.

**Input.** Covers the rounds since the last run, capped to a size the builder picks. It is passed to Hermes as
untrusted data:

- reviewer findings from Changes-requested rounds (each reviewer's `detail`), with stream, project, implementer
  provider and model;
- disagreements, with both verdicts;
- `blocked_reason` and `unblock_action` from Beads tasks blocked during the period;
- the current standing rules of each affected project, and the current Reviewer instructions;
- previously rejected rule texts and rejected Reviewer edits, so they are not proposed again.

**Output.** A list of proposals in one of two kinds:

- `project_rule`: `{project, rule, rationale, evidence: [review ids / stream ids]}`;
- `reviewer_instructions`: `{instructions (full new text), rationale, evidence}`.

Retro proposes only when the same issue appears in at least two separate workstreams. It proposes nothing when
the evidence is weak. Each run records an event with counts.

**Approval.**

- Retro keeps its own `retro_proposals` table (id, kind, project, text, rationale, evidence, base text,
  status, created). It does not use `manager_messages`: that table holds one message per stream and kind, and
  Manager refuses actions on Done streams and while paused. Retro evidence spans several streams, often
  already Done. *(Builder-check call.)*
- Proposals are listed and approved in the Standing rules panel. The From Manager card also shows them and
  opens that panel. Approval works whether Manager is on, paused or deleted.
- A project-rule proposal shows the full rule text with Save and No. Save calls `save_rule`. No is added to
  the existing `rejected_rules:<project>` list, which Manager also reads.
- A Reviewer-instructions proposal uses a new message kind with a sheet that shows a diff from the current
  instructions, plus Apply and No. Apply saves through `bot_profiles` for `reviewer`. No is remembered in a new
  `rejected_reviewer_edits` setting.
- Both kinds show their rationale and evidence links. The links open the workstream or the Reviewer overview.
- Pending proposals appear as a badge on the Standing rules node.

If the Reviewer instructions (or, for a rule, the project's rules file) changed after a proposal was made,
Apply is refused. The owner is asked to run
Retro again.

**Project rules reach the reviewers.** At handoff, the review packet's rules become the Reviewer
instructions, then the project's standing rules under a heading such as "Project standing rules the change
must follow", then `FORMAT`. Reviewers may request changes for a clear rule violation and must cite the rule.
The rules text is part of the review fingerprint, as `rules` already is, so a rule change makes the next
handoff a new review.

**Standing rules editing.** The rules file is markdown made of `## Standing rule` sections, as written by
`save_rule`. The Standing rules panel parses those sections into a list. It lets the owner edit or delete a
rule and writes the file back in the same format. Rules are capped at 8,000 characters when injected, as they
are today. The panel shows a warning when the total exceeds that limit.

### 4. Researcher (question workstreams)

**Creating a question.**

- The ⌘N sheet gets a **Question** toggle.
- **⌘⇧N** opens the sheet with Question already selected.

A question stream has `kind: question` and `origin: question` in its metadata. It uses the default question
agent unless the owner picks one.

**Where it runs.** In the selected folder directly. It gets no worktree and no branch, even in a Git
repository. Its metadata still records `repository` (the Git top level, when there is one), so the project key
and standing rules match the repository's implementation streams.

**Read-only, enforced.** Launch flags alone are not enough, so every layer denies writes:

- **Claude** is launched with `--permission-mode plan`, and its Meridian `PreToolUse` hook denies, in question
  streams: `ExitPlanMode`, `Edit`, `Write`, `NotebookEdit`, and Bash commands that are not on a read-only
  allowlist (for example `git log/show/diff/status/grep`, `rg`, `grep`, `cat`, `ls`, `find` without
  `-delete`/`-exec`, `bd show/list/children`). Builds and tests are denied too, because they write files.
- **Codex** runs with `sandbox_mode = "read-only"` and approval policy `never`, so a write fails instead of
  asking.
- **Manager** never approves anything in a question stream. Permission requests there are left to the owner,
  and the hook has already denied the dangerous ones.
- The terminal-tab **+** is unavailable for question streams, so no writable agent or shell can be added. The
  bridge's `add-terminal` action refuses question streams too.
- Beads writes are not needed: the question session's guide omits task-tracking instructions, and the
  Workflow numbers come from the stream itself.

If a hook-level allowlist turns out to block a useful read-only command, extend the allowlist; never loosen the
deny rules.

**Session instructions.** The session start guide for a question stream:

- replaces the implementation guidance and `HANDOFF_GUIDE` with the Researcher instructions;
- keeps the project standing rules.

**No review.** Question streams never dispatch the Reviewer, even if the agent emits a `meridian-review`
marker.

**Answer and "Build this".**

- The inspector of a question stream shows a **Build this** button once the agent is idle with an answer.
- Clicking it opens the ⌘N sheet, pre-filled:
  - same folder;
  - the provider used for implementation;
  - a brief made of the question title, the last agent answer and a link back to the question.
- On Create:
  - a normal workstream with `origin: from_question` is created;
  - the two streams are linked to each other;
  - the question stream is marked complete.

**Sidebar.** Question streams show a distinct question icon. They live in the same Workstreams list and the
same project groups.

### 5. Storage

Everything is local to the Meridian data directory:

- new settings, such as Retro schedule and threshold, reviewer switches, default question agent, Researcher
  instructions and rejected Reviewer edits, go in `manager_settings` or the existing `bots.json` profile
  store, whichever fits the setting;
- new columns are added with `ALTER TABLE` migrations that run safely on existing databases;
- the `review_requests` map continues to live in `manager/config.json`, but is edited from the Review buddy
  panel.

Nothing is written into any repository or worktree.

## Delivery

The order, with parallel parts suited to sub-workstreams:

1. **Data and scores.** Implementer model recording, stream origin, merge-time and blocker recording, the
   `workflow-summary` command and its tests.
2. **Workflow screen.** Sidebar row, graph, node panels and settings writes. Depends on 1.
3. **Retro** (bot, triggers, proposals, approval sheets, rules editing) and **Researcher** (question streams,
   read-only launch, Build this). These are independent of each other once 1 is merged. Each adds its own nodes'
   panel contents.

Tests follow the existing Python tests in `Tests/`: summary math, episode boundaries, migrations, Retro input
and validation, question-stream launch arguments, and no review dispatch for questions. Swift UI is verified by
running the app with example data.

## Left to the builder

- Exact node coordinates, edge routing and the light and dark colours, following `MeridianStyle.swift`.
- How the Codex implementer model is read.
- The Retro input size cap.
- The exact bridge action names.
- Whether a setting lives in `manager_settings` or `bots.json`.
- Copy text, within the app's existing tone.
