# Ready-to-merge signal and Retro learning from successes

Status: approved by the owner on 2026-12-11. Two independent changes; each can ship on its own.

## Why

Both ideas come from Elvis Sun's "OpenClaw + Codex/Claude Code agent swarm" write-up (Feb 2026):

- A pull request alone is not "done". The owner is pinged once, only when every gate has passed, so a review takes minutes.
- The orchestrator records what worked, not only what failed. Its reward signals are CI passing, AI reviews passing and a human merge.

Meridian already has half of each. This design closes the gap without new surfaces.

## 1. Ready-to-merge signal

### Today

`manager.pull_messages` (`Sources/manager.py`) runs after each `pulls` lookup. The app polls the PRs of every
non-Done workstream about once a minute while the window is open. When a PR's checks first turn green, Manager posts a
From Manager card `PR #N checks passed. Merge it?` with **Merge**, **Open** and **Later**. The trigger is CI only:
draft state, merge conflicts, GitHub `CHANGES_REQUESTED` and Meridian's own Reviewer verdict are ignored. No macOS
notification is sent. `AttentionNotifications.update` notifies only on terminal or agent state "Needs you".

### Approaches

- **A. Tighten the existing Manager card (chosen).** Reuse the poll, the card and the Merge button. Change the
  condition and add a system notification.
- B. A new "Ready to merge" workstream state in the sidebar. PR data lives in the Swift `Store.pulls`, not in the
  bridge's `list` rows, so this is a larger change. It can follow later.
- Rejected: a separate cron monitor like the article's. It would duplicate the existing poll.

### Behaviour

A linked PR is **ready** when all of these hold:

1. `state == "OPEN"` and the summary state is not `DRAFT`.
2. At least one check, all finished, none failed (the current "green" rule).
3. No merge conflict: `attention` does not contain `Merge conflict`.
4. No GitHub change request: `attention` does not contain `Changes requested`.
5. Meridian Reviewer: if the workstream has any review round, the latest one is `Passed` **and** its revision equals
   the workstream's current revision (`workstream_review.current_revision`). If the stream has never been reviewed,
   this gate is skipped and the card says so.
6. No agent in the workstream is `Working`.

When a PR becomes ready, Manager posts one card, `PR #N is ready to merge.`, with a short line listing what passed. The
line reads "CI green, no conflicts, Reviewer passed" or, when gate 5 was skipped, "CI green, no conflicts, no Meridian
review". The buttons stay the same: Merge (when an agent terminal exists), Open and Later.

The signal fires **once per PR head commit** (the summary's `head`). A new push re-arms it. Losing readiness without a
new head, for example a flaky check that goes red then green, does not post a second card for the same head.

The same event also raises a macOS notification. Its title is the workstream title, its subtitle "Ready to merge" and
its body the card text. Clicking it opens that workstream, like the existing "Needs you" notifications.

Unchanged:

- Sub-workstream PRs stay excluded. The parent agent merges them. Behaviour covered by `Tests/test_substreams.py` must keep passing.
- Manager's pause switch still suppresses the card.
- Nothing merges automatically.

### Left to the builder

- How the Swift side learns about the new card to notify. It could use a distinct message kind or marker it already
  reads from `manager.state`, or a field on the message. Pick the smallest change that dedupes across restarts.
- Where to compute `current_revision` cheaply. Call it only when gates 1–4 and 6 already pass.
- Migrating the stored `pr_green:<stream>:<url>` keys to the per-head marker. (Settled in review 178: a one-time
  global migration deletes the old Merge cards instead; `pr_green:` keys are not read.)

## 2. Retro learns from successes

### Today

`retro.build_input` sends Retro only problems: findings from Changes-requested rounds, reviewer disagreements and
blockers. Retro proposes project rules or Reviewer-instruction edits that would prevent repeat issues. The owner
approves or rejects each proposal. Per-agent first-pass rates already show on Workflow → Implement (By provider / By
model), so routing data needs no work here.

### Approaches

- **A. Add successes to the same Retro run (chosen).** Retro also sees streams that went well and may propose
  "do this" project rules through the existing proposal flow.
- B. A separate "playbook" of positive patterns injected into agents. Rejected: it duplicates standing rules.

### Behaviour

A **success** is a workstream that meets both conditions:

- Its review **passed by the second round**. Count the stream's complete review rounds in order, across all of its
  owner terminals, using `workflow_scores.round_result`. Round 1 or round 2 must be `passed`.
- The owner merged its PR (`workflow_data.merged_streams`).

These match the article's reward signals: reviews passed, CI passed (implied by the merge) and a human merge.

*Amended 2026-12-11 by the owner.* The first draft required a pass in the first round. On the owner's real history,
that matched nothing: of 34 merged workstreams, 13 had a complete first round, and all 13 had changes requested. A
second round still filters out messy streams.

For each success not yet assessed, Retro's input gains an entry with:

- the workstream and project;
- the implementer provider and model;
- the handoff's `Request:` text from the review packet;
- when available, the first owner prompt for that workstream from `manager_prompts`.

All free text is wrapped with `manager.untrusted` like the existing inputs, and each field is capped in size like
`MAX_FINDING`. The number of successes per run is capped, most recent first.

Retro's role text gains one sentence. It may propose a positive project rule when the same practice appears in at
least two separate successful workstreams, and it cites those workstreams as evidence. All existing guards still
apply: at least two workstreams, no repeats of rejected or pending proposals, and owner approval required.

Successes are marked read after a successful run. They do **not** count toward the early run threshold. Only
Changes-requested rounds trigger early runs, as today.

**Amended 2026-12-14 (owner decision):** a read success stays in Retro's input for 30 days, so successes from
different weeks can back one rule. The 30 days run from the first run that read it, not from the pass or merge date
(builder's call: an old success still gets one full window). Read successes come along as context but never start a
consult on their own; under the cap, unread successes come first. A success whose packet is unreadable is retired at
once.

The Retro panel shows the evidence for a success-based proposal. Today it shows reviews behind a proposal. For a
success, show the workstream title and the caption `passed review by round 2, merged`.

### Left to the builder

- Storage for "assessed" successes, either a new table or a keyed set alongside `retro_assessed`.
- How `evidence` references a success, given `review 0` already means a blocker.
- The exact caps.

## Non-goals

- Requiring screenshots for UI changes.
- Checking unresolved PR review threads.
- Auto-retrying agents on CI failure. That was a separate idea from the same article; it is not in scope.
- A sidebar "Ready to merge" state (approach 1B).

## Verification

Per the project's standing rules, unit tests alone are not enough:

- **Ready to merge:** with a real PR on a test repository, show the card and the macOS notification appearing only
  after the last gate passes. Show that a new push re-arms it.
- **Retro:** run Retro (**Run now**) on real history that contains at least two qualifying successes. Show the input
  contains them, and that any resulting proposal cites them.
