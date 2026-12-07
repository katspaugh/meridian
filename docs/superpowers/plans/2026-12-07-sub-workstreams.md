# Sub-workstreams Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A workstream's agent can start nested sub-workstreams that branch from and PR into its epic branch, and manages them through events delivered to its terminal.

**Architecture:** A new Python module `Sources/substreams.py` owns the relation (`metadata.parentStream` on ordinary top-level Beads workstreams), the event and message queues in `activity.sqlite`, creation, merging, closing, PR polling and hook decisions. `streams.py` exposes CLI actions and calls the module from its hook, its handoff capture and `streams()`. The manager folds sub-workstreams into their parent's row. SwiftUI nests them in the sidebar and polls a `substream-tick` action.

**Tech Stack:** Python 3 stdlib (sqlite3, subprocess), `git`, `gh`, `bd`, SwiftUI (macOS 15), `unittest`, Swift Testing.

**Spec:** `docs/superpowers/specs/2026-12-07-sub-workstreams-design.md`

## Global Constraints

- One level only: a sub-workstream cannot create sub-workstreams.
- At most **4** sub-workstreams per parent whose Beads status is not `closed`.
- Requires a Git worktree stream (`worktreeRoot`, `worktreeBranch`) whose `origin` remote is a GitHub repo.
- The parent's `worktreeBase` must be an ancestor of `origin/<default branch>`.
- The epic branch is the parent's `worktreeBranch`. Sub-workstream PRs target it; nothing an agent runs merges into the default branch.
- The global manager never Stop-reviews a sub-workstream. Permission (`PermissionRequest`, `PermissionDenied`) and `ExitPlanMode` reviews for sub-workstreams stay with it.
- Event text names sub-workstream PRs by number (`PR #12`), never by URL, so `workstream_links.collect` does not attach sub PRs to the parent.
- Messages typed into terminals go through `manager.tell`, which keeps the existing idle (`Review`/`Ready`) rule. Automatic delivery also skips the focused terminal (`manager_store.setting(db, "focus")`).
- Owner window: `OWNER_WINDOW = 300` seconds.
- New Python modules must be added to `build.sh` (copy list) and to the `exclude` list in `Package.swift`.
- Copy is plain English, one short sentence per event line, like existing manager messages.

## Review Focus

1. The parent is busy or the owner has its terminal focused for a long time. Expected: events stay queued, the parent row says "N updates for the manager", and the inspector's Deliver button sends them. Test: `test_tick_skips_focused_parent_and_deliver_now_sends` in Task 3.
2. Meridian restarts, or the parent compacts, between a sub stop and its delivery. Expected: the queue persists, and SessionStart context lists open sub-workstreams and the queued count. Tests: `test_events_survive_new_connection` (Task 3) and `test_session_start_lists_substreams` (Task 2).
3. A sub-workstream's PR is opened against main. Expected: the sub is told to retarget it, the parent gets an event, and the Merge button never appears for it. Tests: `test_poll_reports_wrong_base_once` (Task 4) and `test_pull_messages_skip_substreams` (Task 5).
4. The parent runs `gh pr merge` on a sub PR directly, or `git push origin main`. Expected: the hook denies it and names `substream-merge`. Test: `test_guard_denies_direct_merge_and_push_to_default` in Task 4.
5. The owner types into a sub-workstream, and its reply would otherwise go to the parent as a question. Expected: the parent gets only the one-line "owner is working with" note. Test: `test_owner_turn_sends_note_not_question` in Task 3.

---

### Task 1: Relation, creation and launch

**Files:**
- Create: `Sources/substreams.py`
- Modify: `Sources/streams.py` (`database()`, `create_stream`, `launch`, `main`), `Sources/codex_session.py:run` (initial prompt), `build.sh`, `Package.swift`
- Test: `Tests/test_substreams.py`

**Interfaces:**
- Produces:
  - `substreams.initialize(db) -> None` creates these tables:
    - `substream_events(id INTEGER PRIMARY KEY, parent TEXT, stream TEXT, kind TEXT, text TEXT, created REAL, delivered REAL)`
    - `substream_messages(id INTEGER PRIMARY KEY, parent TEXT, stream TEXT, text TEXT, created REAL, delivered REAL)`
    - `substream_reported(key TEXT PRIMARY KEY)`, used to dedupe review verdicts and PR states
    - `substream_briefs(stream TEXT PRIMARY KEY, prompt TEXT)`
  - `substreams.parent_of(issue: dict) -> str | None` returns `metadata.parentStream`.
  - `substreams.children(issues: list[dict], parent: str) -> list[dict]` returns top-level issues whose `parentStream == parent`, in creation order.
  - `substreams.default_branch(folder) -> str` uses `git symbolic-ref --short refs/remotes/origin/HEAD` with the `origin/` prefix removed. If that fails, it falls back to `gh repo view --json defaultBranchRef -q .defaultBranchRef.name`.
  - `substreams.create(bridge, parent: str, title: str, brief: str, provider: str | None, terminal: str | None) -> tuple[str, list[str]]` returns the new key and a list of warnings.
  - `substreams.initial_prompt(db, stream) -> str | None`.
  - `streams.create_stream(..., extra_metadata: dict | None = None)` merges `extra_metadata` into the Beads metadata.
  - CLI: `streams.py substream PARENT TITLE BRIEF [PROVIDER]` prints the key, then each warning on its own line. It takes `bridge_lock` only around the cap check, workstream creation and launch; fetch and push run outside it. The caller's terminal comes from `MERIDIAN_TERMINAL` and is stored as `parentTerminal`.

- [ ] **Step 1: Write failing tests** in `Tests/test_substreams.py`. Copy the isolation pattern from `Tests/test_workstream_terminals.py`: import `streams` under a temporary `MERIDIAN_HOME`, then patch `ROOT`, `TERMINALS`, `bd`, `terminals` and `legacy_sessions`. Use a real temporary Git repo with a bare `origin` and default branch `main`, and stub `launch` and `links.repository` (to return `"o/r"`). Tests:
  - `test_create_branches_from_pushed_epic_tip`: the parent worktree has one commit. After `create`, the parent branch exists on origin, and the new stream's `worktreeBase == git rev-parse origin/<parent branch>`. Its metadata has `parentStream`, `epicBranch == parent worktreeBranch` and `parentTerminal`. `initial_prompt(db, key)` contains the brief and the line `Your PR base is <epic>`.
  - `test_create_refuses_nested_cap_non_git_and_foreign_base`. Each case raises `ValueError` with the message in parentheses:
    - parent is a sub-workstream ("Sub-workstreams cannot create sub-workstreams.");
    - 4 open children already ("This workstream already has 4 active sub-workstreams. Merge or close one first.");
    - folder without `worktreeRoot` ("Sub-workstreams need a Git workstream with a GitHub remote.");
    - parent `worktreeBase` not on `origin/main` ("This workstream did not start from main, so it cannot be an epic. Start a new workstream from main.").
  - `test_create_warns_about_uncommitted_parent_changes`: a dirty parent worktree gives the warning `"Uncommitted changes in this workstream are not included in the sub-workstream."`
  - `test_create_defaults_to_parent_provider`.
  - `test_initial_prompt_is_not_an_owner_prompt`: after `create`, `manager_store.record_user_prompt_time(db, key, prompt)` returns `False`, because `create` called `note_tell` with the exact prompt.
- [ ] **Step 2: Run** `python3 -m unittest Tests.test_substreams -v`. Expected: FAIL (`No module named 'substreams'`).
- [ ] **Step 3: Implement.** `create` does the following:
  1. Validates in the order of the tests.
  2. Runs `git fetch origin <default>`, then `git merge-base --is-ancestor <worktreeBase> origin/<default>`.
  3. Runs `git push origin <branch>:refs/heads/<branch>` without force. On rejection it raises "Pull the epic branch from origin, then try again."
  4. Runs `git fetch origin <branch>`.
  5. Calls `create_stream(title, parent sourceFolder, "", provider, start_commit=tip, brief=brief, extra_metadata=...)`.
  6. Stores the prompt and calls `note_tell`.
  7. Calls `bridge.launch(key)`.

  In `launch`, when no other initial prompt is set, use `substreams.initial_prompt`. Do the same in `codex_session.run`. Call `substreams.initialize(db)` in `database()`.
- [ ] **Step 4: Run** `python3 -m unittest Tests.test_substreams -v`, then `python3 -m unittest discover -s Tests`. Expected: all PASS.
- [ ] **Step 5: Commit** `git commit -m "Create sub-workstreams from an epic branch"`.

### Task 2: Agent prompts

**Files:**
- Modify: `Sources/substreams.py`, `Sources/streams.py:agent_context`
- Test: `Tests/test_substreams.py`

**Interfaces:**
- Consumes: `parent_of`, `children` (Task 1).
- Produces: `substreams.guide(bridge, key: str, issues: list[dict], session_start: bool) -> str`. `agent_context` appends it after `HANDOFF_GUIDE`, for the owning stream key.

- [ ] **Step 1: Write failing tests:**
  - `test_guide_for_ordinary_stream_offers_substream_command`: the text contains `substream` with the full `sys.executable streams.py substream <key>` form, the limit of 4, and "prefer sub-workstreams over Task-tool subagents for parallel work that changes code".
  - `test_guide_for_parent_lists_manager_duties`: it contains the `tell`, `substream-merge`, `substream-close` and `substreams` commands, "Never merge the epic pull request", and "Do not open another pull request".
  - `test_guide_for_substream_forbids_questions_and_nesting`: it contains `PR base is <epic>`, `gh pr create --base <epic>`, "Do not use AskUserQuestion or plan mode", and does not contain `substream <key>`.
  - `test_session_start_lists_substreams`: with `session_start=True`, the parent's guide lists `id [state] title` for each open child and `Queued updates: N`.
- [ ] **Step 2: Run** the tests. Expected: FAIL.
- [ ] **Step 3: Implement `guide`.** Make the command paths absolute with `shlex.join([sys.executable, streams.py path, ...])`, as `link_command` does. Omit the ordinary-stream paragraph for non-Git streams.
- [ ] **Step 4: Run** the full suite. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Teach parents and sub-workstreams their roles"`.

### Task 3: Events, delivery and the hook

**Files:**
- Modify: `Sources/substreams.py`, `Sources/streams.py` (`capture_handoff`, `hook`, `main`)
- Test: `Tests/test_substreams.py`

**Interfaces:**
- Consumes: Task 1 tables. `manager.tell(bridge, terminal, text, user_initiated=False)`, `manager_store.note_tell`, `manager_store.user_prompt_age`, `workstream_review.stage`, and the `workstream_reviews`/`workstream_reviewers` tables.
- Produces:
  - `substreams.queue(db, parent, stream, kind, text) -> None`. Kinds: `stopped`, `owner`, `review`, `pr-opened`, `merged`, `closed`, `wrong-base`, `comment`.
  - `substreams.turn_ended(bridge, key: str, reply: str) -> None` is called by `streams.capture_handoff` after `workstream_review.capture`.
  - `substreams.report_reviews(bridge) -> None` queues one `review` event per finished review whose stage is `Passed`, `Changes requested` or `Incomplete`, deduped through `substream_reported` key `review:<id>`.
  - `substreams.deliver(bridge, parent: str, user_initiated=False) -> bool` types all undelivered events for `parent` as one message into its `parentTerminal`, or the parent id when that terminal is closed. It marks them delivered only when `tell` returns True.
  - `substreams.send(bridge, parent, stream, text) -> str` is the `tell` command. It checks the relation, tries `manager.tell` now, and otherwise stores the text in `substream_messages`. It returns `"sent"` or `"queued"`.
  - `substreams.tick(bridge) -> None`:
    1. Runs `report_reviews`.
    2. Delivers queued messages to idle sub-workstreams.
    3. Delivers each parent's events when the parent terminal is not the focused one.
    4. Calls `poll_pulls` (Task 4) at most every 60 s, with the time stored as `manager_store` setting `substream_poll_time`.
  - `substreams.hook_outcome(bridge, key, sid, event) -> manager.Outcome | None`. `streams.hook` calls it before `manager.review`; when it returns non-None, that outcome replaces the manager's.
  - CLI actions:
    - `substreams PARENT` prints a status table;
    - `tell PARENT SUB TEXT`;
    - `substream-tick`;
    - `substream-deliver PARENT`, which is owner-initiated and ignores focus.

**Behavior of `turn_ended`:**
- If the key is not a sub-workstream terminal, it does nothing.
- If the reply's last line starts with `workstream_review.MARKER`, it does nothing; the verdict comes later.
- If `manager_store.user_prompt_age(db, key) < OWNER_WINDOW` and that prompt is newer than the last `tell_time`, it queues `owner` with "The owner is working with <title> directly."
- Otherwise it queues `stopped` with the first 600 characters of the reply.

**Behavior of `hook_outcome`:**
- **Sub-workstream terminal:**
  - `PreToolUse` on `AskUserQuestion` returns `manager.pre_tool("deny", permissionDecisionReason="End your turn and write the question as text. Your manager workstream will answer.")` with state `Working`.
  - `Stop` returns `manager.NOTHING`, which skips the consult.
- **Parent terminal with children, on `Stop`:**
  - If events are queued and the owner did not prompt within `OWNER_WINDOW`, it marks them delivered and returns `Outcome({"decision": "block", "reason": <message>}, "Working", "Reading updates from sub-workstreams.")`. It does not call `manager_store.add_nudge`.
  - If none are queued and some child terminal is `Working`, it returns `manager.NOTHING`.
- **Anything else** returns `None`.

- [ ] **Step 1: Write failing tests:**
  - `test_stop_without_handoff_queues_stopped_event`
  - `test_handoff_waits_for_review_verdict`: the handoff queues nothing. A finished review with both `Passed` queues one `review` event. A second `report_reviews` queues nothing.
  - `test_owner_turn_sends_note_not_question`
  - `test_send_queues_for_busy_sub_and_tick_delivers_when_idle`
  - `test_send_rejects_unrelated_stream`: raises "Not a sub-workstream of this workstream."
  - `test_tick_skips_focused_parent_and_deliver_now_sends`
  - `test_parent_stop_delivers_queue_without_manager_consult`: assert `manager.review` was not called and the output has `"decision": "block"`.
  - `test_parent_stop_waiting_on_children_skips_consult`
  - `test_substream_question_is_denied_and_plan_is_left_to_manager`
  - `test_events_survive_new_connection`
  - `test_event_text_has_no_pr_urls`: queue a `merged` event for a PR URL, and assert the delivered text matches `PR #\d+` and `links.PR.search(text) is None`.
- [ ] **Step 2: Run** the tests. Expected: FAIL.
- [ ] **Step 3: Implement.** The delivered message format, one line per event:
  ```
  Updates from your sub-workstreams:
  - <id> · <title>: <event text>
  Run <substreams command> for status. Reply with <tell command> <id> "…".
  ```
- [ ] **Step 4: Run** the full suite. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Route sub-workstream events to the parent agent"`.

### Task 4: PRs, merge, close, guards

**Files:**
- Modify: `Sources/substreams.py`, `Sources/streams.py:main`
- Test: `Tests/test_substreams.py`

**Interfaces:**
- Consumes: `queue`, `send` (Task 3). `workstream_links.save(db, key, 'pr', label, url)`.
- Produces:
  - `substreams.branch_pull(folder, branch) -> dict | None` runs `gh pr list --head <branch> --state all --json number,url,state,baseRefName,headRefOid --limit 1`.
  - `substreams.poll_pulls(bridge) -> None` runs for each open sub-workstream:
    - a new PR queues `pr-opened`;
    - `baseRefName != epicBranch` queues `wrong-base` and sends the sub "Retarget PR #N to <epic> with gh pr edit N --base <epic>." once per head, keyed `base:<url>:<head>`;
    - `MERGED` into the epic runs `bd close <sub> --force --reason "Merged into the epic branch"` once per PR (a reopened sub stays open), queues `merged`, and marks the epic PR for a retried `ensure_epic_pr`;
    - `MERGED` into another branch queues `wrong-base-merged` and leaves the sub open;
    - an open, reviewed PR whose checks turn green queues `ready` once per head;
    - `CLOSED` queues `closed` once.
  - `substreams.merge(bridge, parent, stream) -> str` fails with an explanation unless all of these hold:
    - the PR is `OPEN` with base `epicBranch`;
    - the latest `workstream_reviews` row for the sub has stage `Passed` and its revision equals the current tree; the only untracked files are the handoff's attachments and local evidence; the tree is pushed and `HEAD` equals the PR head;
    - `gh pr checks <n>` (all checks) exits 0; "no checks reported" counts only in a repository without `.github/workflows`.

    It then runs `gh pr merge <n> --squash --match-head-commit <reviewed head>`, closes the sub in Beads with `--force`, queues nothing (the caller already knows), calls `ensure_epic_pr`, and returns "Merged." with the epic PR URL, or a warning when the epic PR could not be opened (it is retried by the poll).
  - `substreams.close(bridge, parent, stream, reason) -> None` runs `gh pr close` on the sub's open PR, if any, then `bd close <sub> --force --reason <reason>`.
  - `substreams.ensure_epic_pr(bridge, parent) -> str | None`:
    - an open PR with head `epicBranch` and base `<default>` is adopted and linked; one with another base is an error;
    - otherwise, if `git rev-list --count origin/<default>..origin/<epic>` is greater than 0, it runs `gh pr create --draft --base <default> --head <epic> --title <parent title> --body "Epic for sub-workstreams of <parent title>."` and links the PR;
    - otherwise it returns None.
  - Guard, in `hook_outcome`, for `PreToolUse` on `Bash` and GitHub MCP merge tools in a parent-with-children or sub-workstream terminal, including its subagents. Commands are split with `shlex` into simple commands; `env`/`command`/`exec` wrappers are dropped and `sh -c` scripts expanded:
    - deny `gh pr merge` and `gh api …/pulls/N/merge`. In a parent terminal the epic PR merge is allowed once, within 1800 s, after the owner clicked Merge on that PR in Meridian Manager (recorded as `merge_approval:<terminal>`);
    - deny a `git push` whose destination is the default branch;
    - in a sub-workstream, deny `gh pr create` without `--base <epic>` and `gh pr edit --base <other>`.

    Reasons: "Merge sub-workstream pull requests with <substream-merge command>." and "Pushing to <default> is the owner's decision."
  - CLI: `substream-merge PARENT SUB`, `substream-close PARENT SUB REASON`.

- [ ] **Step 1: Write failing tests**, stubbing `gh` with a fake executable on `PATH` that answers from a JSON file:
  - `test_poll_reports_wrong_base_once`
  - `test_poll_merged_closes_sub_and_opens_epic_draft`
  - `test_epic_pr_adopts_existing_parent_pr`
  - `test_epic_pr_skipped_without_commits_ahead`
  - `test_merge_refuses_without_passed_review_on_head`
  - `test_merge_refuses_wrong_base_and_failing_checks`
  - `test_merge_squashes_and_closes_sub`
  - `test_close_closes_pr_and_frees_slot`: after `close`, `create` succeeds with 4 other open children.
  - `test_guard_denies_direct_merge_and_push_to_default`
  - `test_guard_allows_owner_requested_epic_merge`
- [ ] **Step 2: Run** the tests. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Merge and close sub-workstreams through the parent"`.

### Task 5: Rows, manager integration, review base

**Files:**
- Modify:
  - `Sources/streams.py:streams`
  - `Sources/substreams.py`
  - `Sources/manager.py` (`_snapshot`, `_stream_lines`, `pull_messages`)
  - `Sources/soul_bots.py:150`
  - `Sources/manager_comments.py:426,448,608`
  - `Sources/workstream_review.py:snapshot`
- Test: `Tests/test_substreams.py`, `Tests/test_workstream_review.py`

**Interfaces:**
- Produces:
  - Each `streams()` row gets:
    - `parentStream` (str or None);
    - `epicBranch` (str or None);
    - `queuedUpdates` (int, undelivered events where the row is the parent);
    - `subAttention` (bool, any open child is in state `Needs you` or has a blocked task).
  - A parent row whose representative state is `Review`/`Ready` while any open child is `Working` becomes `state="Working"`, `detail="Waiting on N sub-workstreams"`. With `queuedUpdates > 0` and an idle parent, the detail is `"N updates for the manager"`.
  - `substreams.managed(rows) -> list[dict]` drops child rows. Each parent copy gets `subStreams=[{id,title,state,detail[:200]}]`, and the children's `pr` links are appended to its `links`.
  - `manager._snapshot`, the `soul_bots` comment rows and the three `manager_comments` calls use `substreams.managed(bridge.streams())`. `_stream_lines` adds `Sub-workstream <id> [<state>] <title>: <detail>` per entry. `pull_messages` skips rows with `parentStream`.
  - `workstream_review.snapshot`: when `meta.get("epicBranch")`, base is `git merge-base HEAD refs/remotes/origin/<epicBranch>`, falling back to `worktreeBase` when that fails.

- [ ] **Step 1: Write failing tests:**
  - `test_rows_mark_parent_waiting_and_child_attention`
  - `test_managed_folds_children_and_links`
  - `test_overview_lists_substreams_under_parent`: `manager.overview(bridge, managed(rows))` has no `## Workstream <child>` header and does have a `Sub-workstream <child>` line.
  - `test_sweep_cannot_target_substream_terminal`: `_snapshot` `known` lacks the child's terminals.
  - `test_pull_messages_skip_substreams`
  - In `Tests/test_workstream_review.py`, `test_substream_diff_excludes_merged_sibling_code`: a sub worktree merges a newer epic tip that holds a sibling file, and the snapshot diff omits that file.
- [ ] **Step 2: Run** the tests. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the full suite. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Fold sub-workstreams into their parent for the manager"`.

### Task 6: Sidebar, inspector and tick loop

**Files:**
- Modify:
  - `Sources/Meridian.swift` (`Stream` fields and decoder, `workstreamList`, `streamBranch`)
  - `Sources/MeridianStyle.swift` (`needsAttention`)
  - `Sources/WorkstreamInspector.swift` ("Part of", updates row, completion alert)
  - `Sources/AttentionNotifications.swift` (tick loop)
- Test: `Tests/MeridianTests/SubWorkstreamTests.swift`

**Interfaces:**
- Consumes: the Task 5 row fields.
- Produces:
  - `Stream` gets `var parentStream: String? = nil`, `var epicBranch: String? = nil`, `var queuedUpdates = 0` and `var subAttention = false`, all decoded with `decodeIfPresent`.
  - `extension [Stream] { func children(of id: String) -> [Stream]; var topLevel: [Stream] }`.
  - `needsAttention` also returns true for `subAttention`.

- [ ] **Step 1: Write failing Swift tests:**
  - `topLevelExcludesChildren`
  - `childrenKeepCreationOrder`
  - `parentNeedsAttentionWhenChildDoes`
- [ ] **Step 2: Run** `swift test --filter SubWorkstreamTests`. Expected: FAIL.
- [ ] **Step 3: Implement the sidebar:**
  - `workstreamList` groups `matches.topLevel`.
  - A search hit on a child shows its parent and expands it.
  - `streamBranch` becomes a `DisclosureGroup` when there are children or agents. Children come first, each as an indented row: provider icon, title, status dot and `displayState`, with a click that selects that stream. Agents follow, as today.
  - Children in state `Done` show a ✓ and grey text.
- [ ] **Step 4: Implement the inspector:**
  - A sub-workstream shows a "Part of <parent title>" button that selects the parent.
  - A parent with `queuedUpdates > 0` shows "N updates for the manager" with a **Deliver** button, which calls `substream-deliver`.
  - The completion alert lists open children's titles, the way it lists open tasks.
- [ ] **Step 5: Implement the tick loop.** In the 3-second loop of `AttentionNotifications.swift`, run `Bridge.run(["substream-tick"])` when any row has `parentStream`. Use a non-overlapping flag, as `pollPipelines` does.
- [ ] **Step 6: Run** `swift test` and `swift build`. Expected: PASS and a successful build.
- [ ] **Step 7: Commit** `git commit -m "Nest sub-workstreams in the sidebar"`.

### Task 7: User guide, build and end-to-end check

**Files:**
- Modify: `docs/workstreams.md` (new section "Split work into sub-workstreams")

- [ ] **Step 1: Write the section.** Cover what a sub-workstream is, how to ask an agent to split work, where sub-workstreams appear, how the epic PR works, and who merges what. Use the same table style as the rest of the guide.
- [ ] **Step 2: Build.** Run `./build.sh`. Expected: `build/Meridian.app` is signed without errors.
- [ ] **Step 3: Run the end-to-end check in a scratch GitHub-less setup.** Use a temporary repo with a bare `origin`, and `gh` stubbed as in Task 4. Run `streams.py substream`, `substreams`, `tell` and `substream-tick` against an isolated `MERIDIAN_HOME`, and confirm the rows from `streams.py list`. A real GitHub run is left to the owner's first epic. Report it as unverified.
- [ ] **Step 4: Run** `python3 -m unittest discover -s Tests` and `swift test`. Expected: all PASS.
- [ ] **Step 5: Commit** `git commit -m "Document sub-workstreams"`.
