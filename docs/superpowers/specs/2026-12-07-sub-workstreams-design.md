# Sub-workstreams: design

Date: 2026-12-07. Status: draft for owner approval. Builder check done.

Builds on the workstream manager (`2026-11-10-workstream-manager-design.md`) and the proactive manager (`2026-11-10-proactive-manager-design.md`). Everything they say still holds unless this document changes it.

## Why

The owner wants workstreams to replace Claude subagents for parallel work. Subagents "aren't transparent enough": the owner cannot watch one live, talk to it, or correct it mid-way, and only its final message comes back. A sub-workstream is an ordinary workstream: its own terminal, worktree, Beads tasks, PR and review. The owner can open any of them and see or steer what it is doing.

## What the owner decided

These are the owner's words or direct decisions.

- A workstream can create sub-workstreams to parallelize its work. They appear nested under it in the sidebar.
- The original workstream acts as a manager for its sub-workstreams, "similar to Meridian Manager but scoped to that stream".
- The manager is the parent workstream's own live agent (option A), not a scoped instance of the Fable manager consult. It planned the work, so it holds the context, and its conversation with its sub-workstreams stays visible in its terminal.
- Sub-workstreams always open PRs to the same epic branch off main, never directly to main.
- The parent (manager) merges sub-workstream PRs into the epic branch. The owner merges the one epic PR into main.
- Approved as played back: sub-workstreams use the parent's provider by default; the agent prompt prefers sub-workstreams over Task-tool subagents for code-changing parallel work; one level of nesting only; at most four sub-workstreams active at once; a sub-workstream whose PR merged into the epic moves to Completed automatically; every sub-workstream gets the normal Fable + Codex review, and the epic PR gets one too; the feature needs a Git repository with a GitHub remote.
- Build approach 1 (below): a separate parent link on top-level workstreams, and events pushed into the parent's terminal.

## Goals

1. A parent agent can start a sub-workstream with one command and get a working agent in a fresh worktree branched from the epic branch.
2. The owner sees every sub-workstream under its parent in the sidebar, with its own status, and can open it like any workstream.
3. When a sub-workstream stops, asks something, or finishes review, the parent agent learns of it without the owner relaying it, and answers it.
4. Sub-workstream PRs target the epic branch. The epic PR to main collects them.

## Non-goals (first version)

- Sub-workstreams of sub-workstreams.
- Moving an existing workstream under a parent.
- Meridian splitting work automatically. The parent agent decides when and how to split.
- Folders outside Git, or repositories without a GitHub remote.
- Removing Claude subagents. They stay available for short searches and reading.

## Anti-goals

- **Another black box.** Everything the parent tells a sub-workstream and every event it receives must be readable in the parent's terminal or the sub-workstream's own terminal.
- **Anything reaching main without the owner.** No agent merges the epic PR or opens a sub-workstream PR against main.
- **Lost events.** A sub-workstream that stopped must not wait forever because the parent was busy, compacted, or restarted.
- **Breaking ordinary workstreams.** Workstreams without a parent or children behave exactly as today.

## Approaches considered

1. **Separate parent link plus push into the parent terminal (chosen).** A sub-workstream is a top-level Beads issue like any workstream, with `metadata.parentStream`. Task lists, Mark complete and Linear sync keep working unchanged. Events go into a queue and are delivered to the parent through the existing `manager.tell` path. Works for Claude and Codex parents.
2. **Beads hierarchy.** The sub-workstream is a Beads child of the parent. Rejected: every consumer of children treats them as tasks (`streams()`, `terminal_issue`, Linear, Mark complete, the agent prompt), and an agent could close a sub-workstream as if it were a task.
3. **Pull only.** The parent runs a blocking `substreams --wait` in the background and wakes when it exits. Rejected as the only channel: Codex has no background wake-up, and a parent that forgets to restart the wait strands events. Kept as an extra for Claude parents (builder's call below).

## How it works

### Data

- A sub-workstream is a top-level Beads issue with `metadata.parentStream = <parent id>` and `metadata.epicBranch = <branch>`. It also records the parent terminal that created it (`metadata.parentTerminal`), so events go back to that conversation when a stream has several terminals.
- New table in `activity.sqlite` for the event queue: sub-workstream, parent terminal, kind, short text, created, delivered.
- New table, or the same one with a direction column, for messages from the parent waiting for a busy sub-workstream.

### Commands (in `streams.py`)

- `substream PARENT --title T --brief B [--provider claude|codex]` creates a sub-workstream and launches its agent with the brief. It refuses when:
  - PARENT is itself a sub-workstream (one level only);
  - four sub-workstreams of PARENT are not Done;
  - the folder is not Git, has no GitHub remote, or the parent's starting commit is not on the default branch (see "Epic branch").
- `substreams PARENT` prints each sub-workstream: id, title, state, last message, PR and its review and CI state, and queued events. The parent's first look after a restart or compaction.
- `substream-merge PARENT SUB` merges the sub-workstream's PR into the epic branch. It refuses unless the PR's base is the epic branch, both reviewers approved the PR's current head, and CI on that head is green. This is the only way the parent merges. *Builder's call after the builder check.*
- `substream-close PARENT SUB --reason R` abandons a sub-workstream: it closes the sub-workstream's open PR on GitHub, marks the sub-workstream Completed with the reason, keeps its worktree and branch, and frees its slot. The owner can reopen it like any workstream. *Builder's call after the builder check.*
- `tell PARENT SUB "text"` sends a message to a sub-workstream. It checks that SUB belongs to PARENT. If the sub-workstream is busy, the message waits and is delivered when it becomes idle; the command says so. It does not count as an owner prompt in `manager_terminals`.

### Epic branch

- The parent's own branch (`meridian/<id>`) is the epic branch. The parent's worktree stays on it. After a sub-workstream PR merges, the parent pulls and does any integration fixes there.
- On the first `substream`, Meridian pushes the parent's committed HEAD to origin. Each sub-workstream branches from the fetched tip of the epic branch on origin. Uncommitted changes in the parent are not included; the command warns when there are any.
- The epic branch must start from the default branch. If the parent was created from a checkout on another branch (its `worktreeBase` is not an ancestor of `origin/<default>`), `substream` refuses with a plain explanation. *Builder's call, owner may veto.*
- GitHub refuses a PR with no commits between base and head. So Meridian opens the epic PR as a draft lazily, as soon as the epic branch has commits beyond the default branch: usually right after the first sub-workstream PR merges. It links the PR to the parent. *Change from the playback, where the PR opened at the first `substream`.*
- If the parent already has an open PR from its branch when it first calls `substream`, Meridian adopts that PR as the epic PR and leaves its draft state alone. Once a parent has sub-workstreams, its prompt tells it not to open another PR.
- The owner marks the epic PR ready and merges it.

### Guarding main

Agents must not merge anything into main or open a sub-workstream PR against it. *Builder's calls after the builder check:*

- In Claude parent and sub-workstream terminals, a `PreToolUse` guard denies `gh pr merge` and `git push` to the default branch, and points the parent to `substream-merge`. Codex terminals have no tool hooks and rely on the prompt and the after-the-fact base check.
- The proactive manager's **Merge** button is not offered for sub-workstream PRs, because the parent merges those. On the epic PR the owner still gets it. A click there is the owner's own decision, so the parent may carry it out.

### PR base enforcement

- The sub-workstream's agent prompt says its PR base is the epic branch, and gives the exact `gh pr create --base` form.
- PR URLs reach Meridian through `link` and through tool-output scraping (`links.tool_result`, `backfill`). So the check happens where PR details are fetched: add `baseRefName` to `pull_details`. When a sub-workstream's PR targets anything other than its epic branch, Meridian tells the sub-workstream to retarget it and puts an event in the parent's queue.

### Events to the parent

Events: a stop without a review handoff (a question, a blocker, a finished turn without code); the review verdict after a handoff; the PR opened; the PR merged or closed; a PR base mismatch.

- **Order with review.** Reviewer findings already go straight back to the sub-workstream. The parent is told after the review verdict: when both reviewers approve, or when the review is incomplete. A stop with no handoff is delivered right away.
- **Delivery to an idle parent.** `manager.tell` types the queued events into the parent terminal as one message, with each sub-workstream's id and a pointer to `substreams`. Existing rules apply: only when the terminal is idle (Review or Ready), never into the terminal the owner has focused while Meridian is frontmost.
- **Delivery to a Claude parent at its Stop.** When a Claude parent ends its turn and events are queued, its Stop hook returns them as the reason to continue, instead of consulting the global manager. This does not count towards the manager's three-continue loop guard.
- **Parent waiting on children.** When a Claude parent stops with no events queued and sub-workstreams still working, the Stop hook skips the manager consult and lets it stop.
- **The owner's conversations come first.** This follows the existing manager rule: stay out of a conversation the owner is having with an agent.
  - A sub-workstream stop that answers the owner's own prompt is not sent to the parent as something to answer. The owner prompted that turn last, as `manager_terminals.user_prompt_time` shows. The parent gets a one-line note that the owner is working with that sub-workstream. Review verdicts and PR events still go to the parent.
  - Stop-hook delivery to the parent holds off when the owner prompted the parent's current turn. The events wait for idle delivery, which already respects focus.
- **Codex sub-workstreams** report stops through `codex_session.observe`, not hooks. They produce the same events.

### What the global Meridian Manager still does

The owner approved "the global manager stays out of sub-workstreams". Two synchronous cases cannot wait for a parent that may be busy. *Builder's calls, owner may veto:*

- **Permission reviews** in sub-workstreams stay with the global manager. They are a safety second opinion, not management, and the hook must answer while the prompt is on screen.
- **Plan approval** (`ExitPlanMode`) in sub-workstreams stays with the global manager too. Denying it would leave the session stuck in plan mode. Sub-workstream prompts say not to use plan mode.
- **Questions** (`AskUserQuestion`) in sub-workstreams are denied by the hook with: "End your turn and write the question as text. Your manager workstream will answer." The stop then reaches the parent as an event.
- Sub-workstreams get no manager Stop reviews, sweep actions, or comment follow-ups. In the manager's overview, a parent's line summarizes its sub-workstreams (count, states, waiting events) instead of listing them as separate workstreams.
- Comments on a sub-workstream's PR, routed through `linked_stream`, become events in the parent's queue instead of manager follow-ups.
- The parent itself stays under the global manager as today. When the parent cannot settle something, it asks the owner in its own terminal, and the parent shows as Needs input.

### Agent prompts

In `agent_context`:

- **Every workstream** with a GitHub remote: for parallel work that changes code, prefer `substream` over Task-tool subagents. Give the command and its limits.
- **A parent with sub-workstreams:**
  - You manage them.
  - Answer their events with `tell`.
  - Merge a sub-workstream PR into the epic branch once review approved it and CI is green, then pull.
  - Resolve conflicts between sub-workstreams by telling the right one to merge the epic tip.
  - Never merge the epic PR or anything into main.
  - Escalate to the owner only what you cannot decide.

  At SessionStart, list the open sub-workstreams and the number of queued events next to the open child tasks.
- **A sub-workstream:**
  - You are part of the epic led by PARENT.
  - Your PR base is BRANCH.
  - Do not use AskUserQuestion or plan mode. End your turn with the question; your manager answers.
  - Do not create sub-workstreams.

### Review

- A sub-workstream's review diff must show only its own change. Today `workstream_review.snapshot` diffs against `worktreeBase`. A sub-workstream that merged a newer epic tip would then show sibling code to reviewers. For sub-workstreams, diff against the merge base of the working tree's HEAD and the epic branch on origin.
- The parent's own review covers the whole epic against its `worktreeBase`, which is what the epic PR shows.

### Sidebar and inspector

```
▾ Sub-workstreams as transparent…   ● Working · waiting on 2
    ⑂ epic → main · draft #42
    ├ ◆ Sidebar nesting             ● Working
    ├ ◆ Event queue to parent       ◐ Needs input
    └ ◆ Epic branch setup           ✓ Merged
    · subagent: Explore             (as today)
```

- Sub-workstreams appear only under their parent: a level of their own, with status and provider icon, above the parent's Claude subagents (which stay smaller and grey). They are left out of the top-level project groups, inboxes, idle counts and search results' top level. Search still finds them and reveals them under the parent.
- Clicking a sub-workstream opens it as an ordinary workstream. Its inspector shows "Part of <parent>" with a link back.
- **Parent state:**
  - Needs you from the parent's own terminal wins, as today.
  - When the parent's terminal is idle and sub-workstreams are working, it shows "Working · waiting on N sub-workstreams".
  - When events are queued, it shows "N updates for the manager".
- A sub-workstream in Needs you (for example a permission prompt the global manager handed to the owner) raises the parent's attention state too, so the owner finds it from the top level.

### Completion

- When a sub-workstream's PR merges into the epic branch, Meridian closes the sub-workstream (Completed) on the next PR poll and queues a "merged" event for the parent. The worktree stays.
- A sub-workstream whose PR was closed without merge stays open and produces an event.
- The parent's completion stays the owner's action. Mark complete lists open sub-workstreams the way it lists open tasks.

## Testing

- Python unit tests in the existing style:
  - `substream` refusals;
  - metadata and worktree base;
  - event queue ordering with review;
  - Stop-hook delivery and loop-guard exemption;
  - `tell` relation check and queuing;
  - question denial in sub-workstreams;
  - PR base mismatch;
  - auto-completion on merge;
  - review diff base;
  - `streams()` rows nesting and manager overview exclusion.
- Swift: sidebar grouping keeps sub-workstreams out of the top level.
- Manual end-to-end in the Meridian repo:
  1. Start a parent.
  2. Have it start two sub-workstreams.
  3. Watch their events arrive in the parent.
  4. Let the parent merge one PR and see the epic draft PR appear.
  5. Confirm the other sub-workstream's PR targets the epic branch.

## Left to the builder

- Exact table layouts, column names, command flags and output formats.
- Whether to add `substreams --wait` for Claude parents.
- Wording of the agent prompts and event messages, short and specific like existing manager messages.
- How the sidebar distinguishes sub-workstreams from subagents visually, consistent with the existing sidebar.
- Whether the owner can deliver queued events immediately while focused on the parent terminal (for example, a button).
- How to name the epic draft PR (default: the parent's title).
