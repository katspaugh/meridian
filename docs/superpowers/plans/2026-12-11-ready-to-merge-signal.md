# Ready-to-merge Signal Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace Manager's CI-only `PR #N checks passed. Merge it?` card with a `PR #N is ready to merge.` card. The new card fires once per PR head, only when every gate passes, and also raises a macOS notification.

**Architecture:** Gating stays in `manager.pull_messages`, which already runs after every `pulls` lookup. A pure helper
decides readiness from the row, the PR summary and the stream's review history. The card uses a new message kind
`ready`. On its refresh loop, `AttentionNotifications` posts a system notification for each `ready` message it has not
presented before.

**Tech Stack:** Python 3 bridge (`Sources/*.py`, `unittest`), SwiftUI app (`Sources/*.swift`, Swift 6.2).

**Spec:** `docs/superpowers/specs/2026-12-11-ready-to-merge-and-retro-successes-design.md`, section 1.

## Global Constraints

- Card text: `PR #<n> is ready to merge. CI green, no conflicts, Reviewer passed.`, or `... no Meridian review.`
  when the stream was never reviewed. It is one line: `accept_messages` collapses whitespace and truncates at 100
  characters.
- `MERGE_PROMPT` stays byte-identical (`'The PR checks passed. Merge it: '`). The merge guard and
  `Tests/test_substreams.py` depend on its literal text.
- Buttons stay as today: `Merge` (only when an agent terminal exists, value `MERGE_PROMPT + url`), `Open`, `Later`.
- Sub-workstream PRs stay excluded. Manager's pause switch still suppresses the card. Nothing merges automatically.
- One card per PR head (`pull["head"]`). When a summary has no `head`, keep today's not-ready→ready transition rule.
- Notification: title is the workstream title, subtitle `Ready to merge`, body the card text. Clicking it opens the workstream.

## Review Focus

- A PR whose checks flap red→green on the same head must not post a second card. Test it in Task 1.
- A stream whose latest review is `Previous revision` (stale) or `Reviewing` must not count as Reviewer passed. Test it in Task 1.
- The epic and parent-stream Merge flow in `Tests/test_substreams.py` must keep working unchanged. Task 1 runs that file.
- A Manager restart must not re-notify `ready` cards it already showed. Task 2 persists presented `id/revision` keys.
- Upgrade (parent decision, review 178): a one-time global migration replaces seeding from the old `pr_green:` key.
  On the first poll, while the `ready_migrated` setting is unset, delete every `kind='next'` card with a button whose
  label is `'Merge'`, action is `'tell'` and value starts with `MERGE_PROMPT`, then set `ready_migrated` to `'1'`. PRs that pass every gate afterwards get
  an ordinary ready card and one notification each; that small upgrade burst is accepted (Task 1).
- A PR with zero checks is never ready (current rule). Test it in Task 1.

---

### Task 1: Readiness gates in `pull_messages`

**Files:**
- Modify: `Sources/manager.py` (`MERGE_PROMPT`, `pull_messages`, around lines 865–903; `accept_messages` kind whitelist around line 760)
- Test: `Tests/test_proactive_manager.py`

**Interfaces:**
- Produces: `ready_note(row: dict, pull: dict, current_revision: Callable[[], str]) -> Optional[str]`, defined in `manager.py`.
  - Returns `None` when not ready.
  - Otherwise returns the second line of the card.
  - Calls `current_revision()` only when the stream has review history and every other gate already passes.
- Produces: messages of kind `"ready"`, stored through `accept_messages`.
- Consumes:
  - `row["reviewHistory"]`: newest first, each `{"status", "revision", ...}`.
  - `row["terminals"][*]["agents"]` and `row["terminals"][*]["state"]`.
  - `workstream_review.current_revision(bridge, stream)`.

- [ ] **Step 1: Write failing tests.** In `test_proactive_manager.py`, replace `test_pr_transition_is_once_and_later_survives_polling` and add tests. Use `ready = dict(state='OPEN', checks=2, finished=2, failed=0, head='abc')`.
  - `test_ready_card_text_without_review`: a ready PR posts text `'PR #12 is ready to merge. CI green, no conflicts, no Meridian review.'`, kind `'ready'`, buttons labelled `['Merge','Open','Later']` when an agent terminal exists.
  - Upgrade tests (replaced per review 178): a legacy `next` card with a button whose label is `'Merge'`, action is `'tell'` and value starts with `MERGE_PROMPT` is deleted on the first poll even with no lookup results; a `next` card without such a button survives; the migration runs once; a ready PR posts once after it.
  - `test_not_ready_when_draft_conflict_or_changes_requested`: three separate cases, each posting no message.
    - `state='DRAFT'`
    - `attention=['Merge conflict']`
    - `attention=['Changes requested']`
  - `test_not_ready_without_checks`: `checks=0` posts no message.
  - `test_reviewer_gate`:
    - `reviewHistory=[{'status':'Changes requested','revision':'r1'}]` → no card.
    - `[{'status':'Passed','revision':'r1'}]` with `current_revision` patched to `'r2'` → no card.
    - Patched to `'r1'` → card text ends with `CI green, no conflicts, Reviewer passed.`
    - `'Previous revision'` and `'Reviewing'` → no card.
  - `test_not_ready_while_agent_working`: any terminal state `'Working'` → no card; flipping it to `'Ready'` → card.
  - `test_once_per_head`:
    - ready → 1 card; `later`.
    - Same head red (`failed=1`) then green again → still 0 open cards.
    - `head='def'` → 1 new card.
  - `test_without_head_keeps_transition_rule`: the old test body, with new text. Not ready → ready posts. Ready → ready does not. Not ready → ready posts again.

- [ ] **Step 2: Run them and see them fail.**
  Run: `python3 -m unittest Tests.test_proactive_manager -v`
  Expected: the new tests FAIL. Text and kind mismatch, or a card posts where none is expected.

- [ ] **Step 3: Implement.**
  - Add `ready_note` and use it in `pull_messages` in place of the `green` expression.
  - Store the marker per head under the setting key `'pr_ready:' + row['id'] + ':' + url`. The value is the head that was signalled, or `'1'`/`'0'` when there is no head.
  - Upgrade: at the start of the first transaction, if `ready_migrated` is unset, delete every `kind='next'` card with a button whose label is `'Merge'`, action is `'tell'` and value starts with `MERGE_PROMPT`, and set `ready_migrated` to `'1'`. It does not read `pr_green:`, `pr_ready:` or lookup results.
  - Never call `current_revision` while holding `transaction(bridge)`. It opens its own connection and runs git.
    Read the markers first, then compute the gates and revisions outside the transaction, only for PRs whose head
    has not been signalled yet. Then write markers and cards in a second transaction.
  - Pass `newSubject=True` like today, so a new head reopens a card hidden with Later.
  - Add `'ready'` to the kinds `accept_messages` accepts. Keep it out of the `stop` trigger whitelist.
  - Wrap `current_revision` in `lambda: workstream_review.current_revision(bridge, row['id'])`. Treat any exception as not ready.

- [ ] **Step 4: Run tests.**
  Run: `python3 -m unittest Tests.test_proactive_manager Tests.test_substreams Tests.test_manager -v`
  Expected: all PASS, with skipped count unchanged from `main`.

- [ ] **Step 5: Commit.** `git commit -m "Signal a PR as ready to merge only when every gate passes"`

### Task 2: Notify on `ready` cards

**Files:**
- Modify: `Sources/ManagerStore.swift`: the sort order dict around line 200. Put `ready` with `next`, or first.
- Modify: `Sources/AttentionNotifications.swift`: after `manager.refresh()` in the polling loop.
- Docs: `docs/bots.md`. One sentence in the Manager row or near the Scout section says Manager asks to merge only when CI, conflicts and Reviewer all pass, and notifies once per push.

**Interfaces:**
- Consumes: `manager.state?.messages` (`[ManagerMessage]`, with `kind == "ready"`, `id`, `stream`, `text`).
- Produces: `func notifyReady(_ messages: [ManagerMessage], streams: [Stream]) async` in `AttentionNotifications`.
  - It persists presented ids under the `UserDefaults` key `presentedReadyMessages`.
  - It caps the saved list at the most recent 200 ids.

- [ ] **Step 1: Implement `notifyReady`.**
  - Request identifier: `"ready/\(message.id)/\(message.head)"` (amended during review: a text refresh on the same head
    keeps the key, so it never notifies twice). `put_message` upserts per `(stream, kind)`, so the id stays the same
    across pushes and only the head changes.
  - `userInfo`: `["stream": message.stream]`. The existing click handler routes `stream` to `destination`; confirm that it does.
  - Skip if authorization is not `.authorized`.
  - Never re-post an id already in `presentedReadyMessages`.
- [ ] **Step 2: Build.**
  Run: `swift build 2>&1 | tail -5`
  Expected: `Build complete!`
- [ ] **Step 3: Commit.** `git commit -m "Notify when Manager reports a PR ready to merge"`

### Task 3: Live verification (standing rules)

Do this on the epic branch after both sub-workstreams merge, never from a sub-workstream: two parallel installs
would overwrite each other's bundle. A sub-workstream hands off with unit tests and `swift build` only, and lists
live behaviour as unverified.

- [ ] **Step 1: Install.** `./build.sh`, then install to `/Applications`. Record:
  - `shasum` of `build/Meridian.app/Contents/MacOS/Meridian` against the installed one;
  - `diff -r` of the `Contents/Resources` trees;
  - `ps -o lstart,command -p $(pgrep -x Meridian)`, showing the process started after the swap.
- [ ] **Step 2: Real PR.** Use a repository with real CI checks (the owner names it; Meridian's own repo has no CI, and zero checks is never ready). Open a throwaway workstream there and open a PR. Show:
  - no card while checks run;
  - the card plus a macOS notification once green;
  - a click on the notification opening the workstream;
  - a new push producing a second card.
  Paste output and attach screenshots under `Attachments`.
- [ ] **Step 3: Gaps.** List anything that could not be observed live as unverified in the handoff.

## Amended 2026-12-14 (review 182)

- Reviewer passed counts only when the pull request's head commit has the reviewed tree (`workstream_review.head_tree`).
  The latest handoff's uncommitted Local evidence and Attachments are added back to the head's tree before comparing.
  A head pushed from elsewhere and not fetched, any other uncommitted file at review time, or a reviewed folder keeps the card back.
- A stream shows one ready card. A second ready pull request stays unsignalled while another pull request's card is up,
  and posts with its own notification once that card comes down, including after Later on it.

## Amended 2026-12-14 (review 183)

- Notification key: `ready/<id>/<pull>/<head>` (`ready/<id>/<head>` for a card without a pull URL), because the
  stream's one ready row moves between pull requests and two can share a commit.
- A displaced pull request (withdrawn, then its row taken by another pull request) keeps its withdrawal record and
  is posted again once the row is free. Withdrawals run before posts within a poll.
- A visible ready card whose pull request is no longer linked to the stream is withdrawn, freeing the row.
- `head_tree` adds back evidence only at paths the head does not have, so the head's own file at that path is what
  is compared.

## Amended 2026-12-14 (review 184)

- Upgrade from `ready/<id>/<head>` keys: a visible card whose old key was presented takes its new key in that
  place, so it does not notify again; another pull request later taking the row at the same head still notifies.
- A headless pull request's card that was displaced comes back like a headed one (its signal is `'1'`).
