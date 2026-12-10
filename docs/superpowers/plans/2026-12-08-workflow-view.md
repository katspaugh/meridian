# Workflow View Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a native Workflow screen showing Meridian's process as a graph, with review scores, a Retro bot that proposes rule and reviewer-instruction changes, and read-only Researcher question workstreams.

**Architecture:** Python bridge modules own data, scoring and behaviour, and expose JSON through `streams.py` actions. SwiftUI renders a fixed-layout graph from those JSON documents and writes settings back through bridge actions. All state lives in the Meridian data directory (`ROOT`), in SQLite and the existing settings and profile stores.

**Tech Stack:** Swift 6.2 / SwiftUI (macOS 15), Python 3 (system `/usr/bin/python3`), SQLite, Hermes CLI for the Retro assessment, `unittest`-style tests in `Tests/`.

**Spec:** `docs/superpowers/specs/2026-12-08-workflow-view-design.md`. Every executor reads it first.

## Execution shape

The work runs as sub-workstreams that branch from the epic branch `meridian/8887c006f775`.

- **Wave 1** runs in parallel. Each stream touches mostly separate code.
  - **S1 Data & scores:** Tasks 1–3.
  - **S3 Retro backend:** Tasks 4–7.
  - **S4 Researcher:** Tasks 8–10.
- **Wave 2** starts after all three wave-1 PRs merge into the epic branch.
  - **S2 Workflow screen:** Tasks 11–13. It consumes every bridge action listed below.

Expected textual overlaps are resolved by the orchestrator at merge time:
- `streams.create_stream` signature (S1 and S4);
- `workstream_review.handoff` (S1, S3 and S4);
- the `streams.py` action dispatch.

Keep each change in those places small and local.

## Global Constraints

- **Storage.** No file is ever written into a repository or worktree by these features. Everything stays under `ROOT` (`~/Library/Application Support/Meridian` or `MERIDIAN_HOME`).
- **Migrations.** New SQLite columns are added with guarded `ALTER TABLE ... ADD COLUMN` inside each module's `initialize(db)`. They must work on existing databases, and running them twice is a no-op.
- **Approval.** Retro never applies a change itself. Only an owner action (`retro-decide`) writes rules or Reviewer instructions.
- **Read-only questions.** A question stream can never write to its folder through any agent, hook approval, added terminal or Manager approval.
- **Removed screens.** The Workflow screen shows no lists of workstreams and no activity feed. Do not recreate the removed dashboard or Sprint board.
- **Copy.** UI copy is English, in the app's existing tone. Sidebar row title: `Workflow`. Period segments: `7 days`, `30 days`, `All`. Project segment default: `All projects`.
- **Defaults.**
  - Retro schedule: Weekly. Early-run threshold: 5 Changes-requested rounds.
  - Retro proposes only for an issue seen in ≥ 2 distinct workstreams.
  - Default question agent: Claude.
  - Injected rules cap: 8,000 characters, as today.
- **Tests.** Python tests are `unittest` classes in the existing style (see `Tests/test_manager_store.py`). Run all with `/usr/bin/python3 -m unittest discover -s Tests -p 'test_*.py'`, or one file with `/usr/bin/python3 -m unittest Tests/<file>.py`. Swift tests run with `swift test`. The build check is `./build.sh`.

## Review Focus

1. **A fresh install with no reviews, no merges and no Hermes.** The summary returns zeros and `"No reviews yet"`. The screen renders without errors, and Retro reports "Install Hermes…" in its state instead of crashing. Tested in Tasks 3, 6 and 12.
2. **A Retro proposal whose base text changed before Apply** (the owner edited rules or instructions meanwhile). `retro-decide apply` must refuse with a clear message and leave the files untouched. Tested in Task 7.
3. **A question stream in a Git repository.** The repository's standing rules are applied, no worktree is created, and the original checkout's files are unchanged after a session that tries `Write` and `sed -i`. Tested in Tasks 8 and 9.
4. **A rules file with hand-written text before the first `## Standing rule` heading, or an empty section.** Parsing and rewriting keep the preamble verbatim and drop only the section the owner deleted. Tested in Task 5.
5. **A stream with two linked PRs that both merge in the period, plus a Review buddy stream whose PR merges.** Merged counts the first stream once and excludes the Review buddy stream. Tested in Task 2.

---

## S1 — Data & scores

### Task 1: Implementer model and stream origin

**Files:**
- Modify: `Sources/workstream_review.py` (`initialize`, `handoff`)
- Modify: `Sources/streams.py` (`create_stream`, metadata)
- Modify: `Sources/manager_comments.py` (`open_stream`), `Sources/manager_reviews.py` (stream creation path)
- Test: `Tests/test_workstream_review.py`, `Tests/test_workstream_origin.py` (new)

**Interfaces:**
- Produces:
  - columns `workstream_reviews.implementer_provider TEXT`, `workstream_reviews.implementer_model TEXT`;
  - `workstream_review.implementer(bridge, owner: str) -> tuple[str, str | None]`;
  - stream metadata key `origin ∈ {"manual","scout","review_buddy"}`, set by `create_stream(..., origin="manual")`;
  - `streams.stream_origin(metadata: dict, review_buddy: bool) -> str`. It returns:
    - `"question"` if `metadata.get("kind") == "question"`;
    - `"from_question"` if `metadata.get("fromQuestion")`;
    - otherwise `metadata["origin"]`;
    - otherwise `"review_buddy"` if `review_buddy`, else `"manual"`.

- [ ] **Step 1: Write failing tests**
  - `test_handoff_records_implementer_model`: for a Claude owner whose transcript's last assistant message has `"model": "claude-opus-5-5"`, the inserted `workstream_reviews` row has `implementer_provider == "claude"` and `implementer_model == "claude-opus-5-5"`.
  - `test_implementer_model_unknown_is_null`: a Codex owner without a readable model gives `("codex", None)`.
  - `test_initialize_twice_is_noop`: calling `initialize` twice on an existing DB without the columns adds them once and raises nothing.
  - `test_stream_origin_rules`: covers all five branches of `stream_origin`.
  - `test_scout_and_review_buddy_set_origin`: streams opened by `manager_comments.open_stream` and the Review buddy path carry `origin` values `"scout"` and `"review_buddy"`.
- [ ] **Step 2: Run tests and see them fail.** Run `/usr/bin/python3 -m unittest Tests/test_workstream_review.py Tests/test_workstream_origin.py`. Expected: failures on missing columns and functions.
- [ ] **Step 3: Implement.** `implementer` gets the provider from `workstream_terminals.provider` for `owner`, or from the stream's provider.
  - **Claude:** scan the transcript (`activity.transcript`) from the end for the last `"type":"assistant"` line and read `message.model`.
  - **Codex:** read the model from the Codex session or thread state that `codex_session` already tracks. If that is not available, return `None`.

  Write both columns in the existing `INSERT INTO workstream_reviews`.
- [ ] **Step 4: Run the tests and see them pass.** Same command. Expected: PASS.
- [ ] **Step 5: Commit.** Message: `Record implementer model and workstream origin`.

### Task 2: Merge-time recording

**Files:**
- Create: `Sources/workflow_data.py`
- Modify: `Sources/streams.py` (the `pulls` action records merges), `Sources/Meridian.swift` only if the `pulls` request fields live there
- Test: `Tests/test_workflow_data.py` (new)

**Interfaces:**
- Produces:
  - table `pr_merges(stream TEXT, url TEXT, author TEXT, merged_at REAL, PRIMARY KEY(stream,url))`;
  - `workflow_data.initialize(db)`;
  - `workflow_data.record_merge(db, stream: str, url: str, author: str, merged_at: float) -> None`, which keeps the first `merged_at`;
  - `workflow_data.merged_streams(db, since: float | None, viewer: str, exclude: set[str]) -> set[str]`.

- [ ] **Step 1: Write failing tests**
  - `test_record_merge_keeps_first_time`;
  - `test_merged_streams_counts_stream_once`: two PRs on one stream both inside the period return a set containing the stream once;
  - `test_merged_streams_excludes_other_authors_and_review_buddy`: a PR with `author != viewer`, and any stream in `exclude`, are absent.
- [ ] **Step 2: Run** `/usr/bin/python3 -m unittest Tests/test_workflow_data.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Add `mergedAt` and `author { login }` to the PR details query used by the `pulls` action. When a PR's state is MERGED, call `record_merge` with the viewer login cached from `gh api user`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** Message: `Persist pull request merge times`.

### Task 3: Scores and the `workflow-summary` action

**Files:**
- Create: `Sources/workflow_scores.py`
- Modify: `Sources/streams.py` (action `workflow-summary`)
- Test: `Tests/test_workflow_scores.py` (new)

**Interfaces:**
- Consumes: Task 1 columns and `stream_origin`; Task 2 `merged_streams`; `manager_store.project_key`.
- Produces:
  - `workflow_scores.round_result(statuses: list[str]) -> "changes" | "passed" | "incomplete"`. It returns `"changes"` if any status is `"Changes requested"`, `"passed"` if all are `"Passed"`, and `"incomplete"` otherwise.
  - `workflow_scores.summary(bridge, period: "7d"|"30d"|"all", project: str) -> dict`.
  - Bridge action `streams.py workflow-summary <7d|30d|all> <project-key|all>`, which prints this JSON:

```json
{"period":"30d","project":"all","projects":[{"key":"…","label":"meridian"}],
 "headline":"62% pass first review",
 "intake":{"manual":14,"scout":9,"review_buddy":3,"question":6},
 "implement":{"handoffs":26,"by_provider":{"claude":{"episodes":15,"first_pass":10}},"by_model":{"claude-opus-5-5":{"episodes":9,"first_pass":7}}},
 "review":{"rounds":40,"incomplete":2,"episodes":26,"first_pass":16,"first_pass_rate":0.62,"rounds_to_pass":1.5,"disagreements":4,"changes_requested":10},
 "merged":19,
 "questions":{"asked":6,"answered":5,"built":2}}
```

`headline` is `"No reviews yet"` when `episodes == 0`. `first_pass_rate` is `null` in that case.

- [ ] **Step 1: Write failing tests** against a temporary DB with seeded rows.
  - `test_round_result_mixed`: `["Changes requested","Failed"] → "changes"`, `["Passed","Failed"] → "incomplete"`, `["Passed","Passed"] → "passed"`.
  - `test_stale_delivered_round_counts_as_changes`: a round with `delivered=2` and a Changes-requested reviewer counts in `changes_requested`.
  - `test_episode_boundaries`: rounds C, C, P, C, P for one `(stream, owner)` give 2 episodes, `first_pass == 0` and `rounds_to_pass == 2.5` (mean of 3 and 2 complete rounds in the two passed episodes).
  - `test_first_pass_by_provider_and_model`.
  - `test_disagreement_count`: one Passed plus one Changes requested counts as 1.
  - `test_period_and_project_filters`.
  - `test_empty_install_summary`: no rows gives `headline == "No reviews yet"`, all counts 0 and `first_pass_rate is None`.
  - `test_question_counts`: `asked` counts streams with origin `question`; `answered` counts closed ones; `built` counts `from_question`.
- [ ] **Step 2: Run** `/usr/bin/python3 -m unittest Tests/test_workflow_scores.py`. Expected: FAIL.
- [ ] **Step 3: Implement `summary`.** Order rounds per `(stream, owner)` by `created`. An episode ends at the first `"passed"` round. `"incomplete"` rounds are skipped for rates, but counted in `review.incomplete`. A stream's project is `manager_store.project_key` of its metadata row.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** Message: `Add workflow scores summary`.

---

## S3 — Retro backend

### Task 4: Blocker history

**Files:**
- Create: `Sources/retro.py` (holds the history, proposals and the run)
- Modify: the place Meridian already lists Beads children for the inspector or Manager snapshot (`streams.py` or `manager.py`); call `retro.observe_blockers`
- Test: `Tests/test_retro.py` (new)

**Interfaces:**
- Produces:
  - table `blocker_history(stream TEXT, task TEXT, reason TEXT, action TEXT, first_seen REAL, last_seen REAL, PRIMARY KEY(stream,task,reason))`;
  - `retro.initialize(db)`;
  - `retro.observe_blockers(db, stream: str, children: list[dict], now: float) -> None`;
  - `retro.blockers_since(db, since: float) -> list[dict]`.

- [ ] **Step 1: Failing tests**
  - `test_observe_records_and_updates_last_seen`;
  - `test_unblocked_task_history_survives`: observing the same task later without `blocked_reason` keeps the earlier row;
  - `test_blockers_since_filters_by_last_seen`.
- [ ] **Step 2: Run** `/usr/bin/python3 -m unittest Tests/test_retro.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Read `metadata.blocked_reason` and `metadata.unblock_action` from each child whose status is `blocked`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** Message: `Record blocker history for Retro`.

### Task 5: Standing rules parsing and reviewers receive project rules

**Files:**
- Modify: `Sources/manager_store.py` (rules helpers)
- Modify: `Sources/workstream_review.py` (`handoff` builds `rules`)
- Modify: `Sources/streams.py` (actions `rules-list`, `rules-save`)
- Test: `Tests/test_manager_store.py`, `Tests/test_workstream_review.py`

**Interfaces:**
- Produces:
  - `manager_store.parse_rules(text: str) -> tuple[str, list[str]]` returns `(preamble, rules)`;
  - `manager_store.render_rules(preamble: str, rules: list[str]) -> str`. Its output uses the `save_rule` format: `"\n## Standing rule\n\n" + rule + "\n"` per rule.
  - Action `rules-list <project-key|all>` prints `[{"project":key,"label":name,"rules":[...],"chars":n,"over_limit":bool}]`.
  - Action `rules-save <project-key>` reads `{"rules":[...]}` from stdin and rewrites the file, keeping the preamble.

- [ ] **Step 1: Failing tests**
  - `test_parse_render_roundtrip`: a file written by repeated `save_rule` calls parses and renders back byte-for-byte;
  - `test_parse_keeps_preamble_and_drops_empty_sections`;
  - `test_rules_save_deletes_one_rule`;
  - `test_over_limit_flag`: more than 8,000 characters sets `over_limit`;
  - `test_handoff_rules_include_project_rules`: the review `rules` is the Reviewer prompt, then `"\n\nProject standing rules the change must follow:\n"` and the project's rules, then `"\n\n" + FORMAT`. It equals the prompt plus `FORMAT` when the project has no rules.
- [ ] **Step 2: Run** `/usr/bin/python3 -m unittest Tests/test_manager_store.py Tests/test_workstream_review.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** In `handoff`, compute the project key from the stream metadata as `agent_context` does.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** Message: `Give reviewers the project's standing rules and make rules editable`.

### Task 6: Retro run (Hermes) and triggers

**Files:**
- Modify: `Sources/retro.py`, `Sources/bot_profiles.py` (add role `retro`), `Sources/soul_bots.py` (`run` dispatch for `retro`), `Sources/manager_brain.py` (schema for trigger `retro`)
- Modify: `Sources/streams.py` (actions `retro-state`, `retro-settings`; `bot-run retro` already routes through `soul_bots.run`)
- Test: `Tests/test_retro.py`

**Interfaces:**
- Consumes: Task 4 `blockers_since`; review tables; `manager_store.project_rules`; `rejected_rules:<project>`; `bot_profiles.get(root,"reviewer")["prompt"]`.
- Produces:
  - role `retro` in `bot_profiles.ROLES`, with title `Retro` and description `Finds repeat review findings and proposes rule and reviewer changes.`;
  - settings `retro_schedule ∈ {"weekly","daily","off"}` (default `weekly`), `retro_threshold` (int, default 5) and `retro_last_run` (epoch);
  - `retro.due(db, now) -> bool`: true when the schedule interval has elapsed, or when the number of Changes-requested rounds since `retro_last_run` is ≥ `retro_threshold`; false when the schedule is `off` or the bot is paused;
  - `retro.build_input(bridge, since: float) -> dict`;
  - `retro.run(bridge, manual: bool) -> dict` returns `{"proposals": n, "error": str}`;
  - Hermes reply schema `{"proposals":[{"kind":"project_rule","project":str,"rule":str,"rationale":str,"evidence":[{"stream":str,"review":int}]} | {"kind":"reviewer_instructions","instructions":str,"rationale":str,"evidence":[...]}]}`;
  - action `retro-state`, which prints `{"enabled":bool,"schedule":str,"threshold":int,"last_run":float|null,"error":str,"counts":{"proposed":n,"accepted":n,"rejected":n},"pending":[proposal…]}`;
  - action `retro-settings`, which reads `{"schedule":…, "threshold":…}` from stdin.

- [ ] **Step 1: Failing tests.** Mock `manager_brain.consult`.
  - `test_due_weekly_and_threshold`;
  - `test_due_off_or_paused_is_false`;
  - `test_build_input_contents`: contains findings from Changes-requested rounds with stream, project and implementer, the disagreements, blockers, current rules, current Reviewer instructions, and rejected rules and edits, all marked untrusted;
  - `test_run_drops_proposals_with_single_stream_evidence`: evidence must name ≥ 2 distinct streams;
  - `test_run_drops_previously_rejected`;
  - `test_run_without_hermes_sets_error`: `FileNotFoundError` sets `retro_error` to the existing install message and creates no proposals;
  - `test_run_records_event_and_last_run`.
- [ ] **Step 2: Run** `/usr/bin/python3 -m unittest Tests/test_retro.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Call it from the existing scheduled bot tick, the same way other built-in bots are polled, using `retro.due`. Cap the input to the most recent 60 Changes-requested rounds and 4,000 characters per finding (builder's call per spec).
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** Message: `Add the Retro bot`.

### Task 7: Proposals store and owner decisions

**Files:**
- Modify: `Sources/retro.py`, `Sources/streams.py` (action `retro-decide`)
- Test: `Tests/test_retro.py`

**Interfaces:**
- Produces:
  - table `retro_proposals(id INTEGER PRIMARY KEY, kind TEXT, project TEXT, text TEXT, rationale TEXT, evidence TEXT, base TEXT, status TEXT DEFAULT 'pending', created REAL)`. Here `base` is the current rules file or Reviewer instructions at proposal time.
  - `retro.decide(bridge, proposal_id: int, action: "apply"|"no") -> None`, which raises `ValueError` with a clear message on refusal.
  - Action `retro-decide <id> <apply|no>`.

- [ ] **Step 1: Failing tests**
  - `test_apply_project_rule_calls_save_rule`;
  - `test_no_project_rule_appends_rejected_rules`;
  - `test_apply_reviewer_instructions_saves_profile`: uses `bot_profiles.save` for `reviewer`;
  - `test_no_reviewer_edit_remembered`: `rejected_reviewer_edits` setting;
  - `test_apply_refused_when_base_changed`: for both kinds, after the base file or prompt changed, it raises `ValueError("…changed since Retro proposed this. Run Retro again.")` and nothing is written;
  - `test_decide_works_when_manager_paused`.
- [ ] **Step 2: Run** `/usr/bin/python3 -m unittest Tests/test_retro.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** Message: `Let the owner apply or reject Retro proposals`.

---

## S4 — Researcher

### Task 8: Question streams: creation, no worktree, no review

**Files:**
- Modify: `Sources/streams.py` (`create_stream`, `agent_context`, `capture_handoff`, the `add-terminal` path, the `create` action args)
- Modify: `Sources/workstream_review.py` (`handoff` refuses question streams)
- Test: `Tests/test_researcher.py` (new)

**Interfaces:**
- Produces:
  - `create_stream(..., kind: str = "build")`. With `kind="question"` it sets metadata `kind: "question"`, uses the chosen folder directly with no worktree, and still records `repository` as the Git top level when there is one.
  - Settings `question_provider` (default `"claude"`) and `researcher_prompt`, the default Researcher instructions in `streams.RESEARCHER_GUIDE`.
  - Action `researcher-settings`: no stdin prints the settings, JSON stdin saves them.
  - `create` action flag `--question`.

- [ ] **Step 1: Failing tests**
  - `test_question_stream_has_no_worktree_and_records_repository`;
  - `test_question_project_key_matches_repository_streams`;
  - `test_agent_context_question_uses_researcher_guide`: contains `researcher_prompt` and the project rules, and contains neither `HANDOFF_GUIDE` nor the Beads task-management instructions;
  - `test_question_handoff_never_dispatches_review`: a `meridian-review` marker in a question stream creates no `workstream_reviews` row;
  - `test_add_terminal_refused_for_question`.
- [ ] **Step 2: Run** `/usr/bin/python3 -m unittest Tests/test_researcher.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** Message: `Add question workstreams`.

### Task 9: Enforced read-only sessions

**Files:**
- Modify: `Sources/streams.py` (`launch` adds `--permission-mode plan` for question streams, `hook` denies writes), `Sources/codex_session.py` (read-only sandbox, `approval_policy="never"`), `Sources/manager.py` (never approve in question streams)
- Test: `Tests/test_researcher.py`

**Interfaces:**
- Produces:
  - `streams.question_tool_decision(tool: str, tool_input: dict) -> "allow" | "deny"`;
  - `streams.READ_ONLY_COMMANDS`, the allowlist from the spec, section 4.

- [ ] **Step 1: Failing tests**
  - `test_claude_question_launch_args`: the args contain `--permission-mode plan`;
  - `test_codex_question_launch_read_only`: the app-server config has `sandbox_mode="read-only"`, `approval_policy="never"` and no `sandbox_workspace_write.writable_roots`;
  - `test_decision_denies_writes`: `ExitPlanMode`, `Edit`, `Write` and `NotebookEdit` are denied, and so is Bash for `sed -i x f`, `echo a > f`, `make`, `npm test`, `swift build`, `git commit`, `find . -delete`, `rm f`, `cat a | tee b` and `cd x && rm y`;
  - `test_decision_allows_reads`: allowed are `Read`, `Grep`, `Glob`, `WebFetch`, and Bash for `git log -5`, `rg foo`, `ls -la`, `cat README.md` and `bd show X`;
  - `test_manager_never_approves_in_question_stream`: Manager's review path returns no `approve` for a question stream;
  - `test_hook_denies_in_question_stream_only`: the same `Write` event in a build stream is not denied by this rule.
- [ ] **Step 2: Run** `/usr/bin/python3 -m unittest Tests/test_researcher.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Parse Bash with `shlex`. Deny on any redirection (`>`, `>>`), on a pipe into a non-allowlisted command, or on `;`, `&&` or `||` chains where any part is not allowlisted. Allowlist matching is by program plus subcommand for `git` and `bd`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** Message: `Enforce read-only Researcher sessions`.

### Task 10: Researcher UI: ⌘N toggle, ⌘⇧N, icon, Build this

**Files:**
- Modify: `Sources/Meridian.swift` (new-workstream sheet: `Question` toggle; `⌘⇧N` shortcut; `+` hidden for question streams; sidebar question icon)
- Modify: `Sources/WorkstreamInspector.swift` (`Build this` button)
- Modify: `Sources/streams.py` (action `build-from-question <stream>` returns a prefilled draft; `create` accepts `--from-question <id>`, which sets `fromQuestion`, links both streams and closes the question)
- Test: `Tests/test_researcher.py`

**Interfaces:**
- Consumes: Task 8 `--question` and settings.
- Produces:
  - action `build-from-question <id>`, which prints `{"folder":…, "provider":…, "brief":…}`. The brief is the question title, the last assistant answer and the question link.
  - Metadata `fromQuestion: <id>`.

- [ ] **Step 1: Failing tests**
  - `test_build_from_question_draft`: the brief contains the title, the last answer text and the link;
  - `test_create_from_question_links_and_closes`.
- [ ] **Step 2: Run** `/usr/bin/python3 -m unittest Tests/test_researcher.py`. Expected: FAIL.
- [ ] **Step 3: Implement** the Python side, then the Swift UI.
  - **Build this** is enabled when the question stream's agent is idle, and opens the ⌘N sheet prefilled from the draft.
  - The question icon is SF Symbol `questionmark.bubble`.
- [ ] **Step 4: Verify.** Run the tests (expected PASS). Then run `./build.sh` (expected: a successful build). Then launch `build/Meridian.app`, create a question in the Meridian checkout, ask it to write a file, and confirm the write is denied. Capture a screenshot of the sidebar icon and the Build this button.
- [ ] **Step 5: Commit.** Message: `Add Researcher question UI and Build this`.

---

## S2 — Workflow screen (wave 2)

### Task 11: Settings bridge for panels

**Files:**
- Modify: `Sources/streams.py` (actions `reviewer-settings` and `review-requests`), `Sources/workstream_review.py` (respect reviewer switches)
- Test: `Tests/test_workstream_review.py`, `Tests/test_manager_reviews.py`

**Interfaces:**
- Produces:
  - setting `reviewers_enabled`, a JSON list (default `["claude","codex"]`). `handoff` creates reviewer rows only for enabled providers, and refuses to save an empty list with `ValueError("Keep at least one reviewer on.")`.
  - Action `reviewer-settings`: no stdin prints `{"enabled":[…],"instructions":str}`, JSON stdin saves them. Instructions are saved through `bot_profiles.save` for `reviewer`.
  - Action `review-requests`: no stdin prints `{"github_repositories":[…]|null,"review_requests":{repo:path}}`, and JSON stdin saves them into `manager/config.json` while keeping its other keys.

- [ ] **Step 1: Failing tests**
  - `test_handoff_only_enabled_reviewers`;
  - `test_reviewers_cannot_all_be_off`;
  - `test_review_requests_roundtrip_keeps_other_config_keys`;
  - `test_review_requests_repo_must_be_in_scope`: a mapped repository not in `github_repositories`, when that list is set, raises `ValueError`.
- [ ] **Step 2: Run** `/usr/bin/python3 -m unittest Tests/test_workstream_review.py Tests/test_manager_reviews.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** Message: `Expose reviewer and review-request settings to the app`.

### Task 12: Workflow pane, graph and summary model

**Files:**
- Create: `Sources/WorkflowModel.swift` (Codable types matching `workflow-summary`, `retro-state` and `rules-list`; loader through `Bridge.run`)
- Create: `Sources/WorkflowView.swift` (toolbar filters, fixed-layout graph drawn with `Canvas` for edges and SwiftUI cards for nodes)
- Modify: `Sources/Meridian.swift` (`Pane.workflow`; `Workflow` sidebar row above Bots with the headline subtitle; `⌥⌘I` toggles the node panel)
- Test: `Tests/MeridianTests` (a decoding test with a fixture JSON for each action, including the empty-install summary)

**Interfaces:**
- Consumes: the JSON of `workflow-summary` (Task 3), `retro-state` (Task 6) and `rules-list` (Task 5).
- Produces:
  - `enum WorkflowNode: String, CaseIterable { case newWorkstream, scout, reviewBuddy, implement, review, merged, askQuestion, researcher, answered, retro, standingRules }`;
  - `struct WorkflowSummary: Decodable`, `struct RetroState: Decodable` and `struct ProjectRules: Decodable`;
  - `WorkflowView(selected: Binding<WorkflowNode?>)`.

- [ ] **Step 1: Write the failing decoding tests** with fixtures. One is copied from the Task 3 JSON block, one is an empty install, and one is a `retro-state` with two pending proposals.
- [ ] **Step 2: Run** `swift test`. Expected: FAIL to compile.
- [ ] **Step 3: Implement the model and the view.**
  - **Graph.** Node positions and edges follow mockup A and the spec table.
  - **Edge labels:**
    - `Changes requested · N` on Review → Implement;
    - `Build this · N` on Answered → Implement;
    - `findings, blockers` on Review → Retro.
  - **Styling.**
    - The Retro and Standing rules nodes, and the edges to and from them, use a purple dashed style.
    - Dimmed nodes are Scout or Review buddy when paused, and Retro when its schedule is `off`.
    - The selected node gets an accent border.
  - **Refresh.** Reload on appear, on filter change, and on the app's existing refresh tick.
  - **Errors.** A failed bridge call shows an inline error in the pane, never a crash.
- [ ] **Step 4: Verify.** Run `swift test` (expected PASS), then `./build.sh` (expected success). Launch the app, open Workflow, and screenshot it in light and dark mode.
- [ ] **Step 5: Commit.** Message: `Add the Workflow screen`.

### Task 13: Node panels and Retro approval UI

**Files:**
- Create: `Sources/WorkflowPanels.swift`
- Modify: `Sources/ManagerView.swift` or the From Manager card (show pending Retro proposals and open the Standing rules panel)
- Test: `Tests/MeridianTests` (an encoding test for each settings payload)

**Interfaces:**
- Consumes:
  - `reviewer-settings`, `review-requests` (Task 11);
  - `retro-state`, `retro-settings`, `retro-decide`, `bot-run retro` (Tasks 6–7);
  - `rules-list`, `rules-save` (Task 5);
  - `researcher-settings` (Task 8);
  - the existing `bot-pause` for the Scout, Review buddy and Retro switches.

- [ ] **Step 1: Write failing encoding tests** for the `reviewer-settings`, `review-requests`, `retro-settings`, `rules-save` and `researcher-settings` payloads.
- [ ] **Step 2: Run** `swift test`. Expected: FAIL.
- [ ] **Step 3: Implement the panels** per the spec's "Node panel contents" table.
  - **Proposals.**
    - A project-rule proposal shows the full text with `Save` and `No`.
    - A Reviewer-instructions proposal opens a sheet with a line diff from the current instructions, plus `Apply` and `No`.
    - Evidence rows open the workstream, or `Bots → Reviewer`.
    - A refused Apply shows the bridge's message.
  - **Settings → Bots → Reviewer** keeps a link `Edit in Workflow` that selects the Review node.
- [ ] **Step 4: Verify.** Run `swift test` (expected PASS), then `./build.sh`. In the running app:
  - toggle the Codex reviewer off and on;
  - edit a rule and confirm the rules file changed;
  - use `Run now` on Retro with Hermes available and confirm proposals appear. With no Hermes, confirm the error appears in the panel.

  Screenshot each panel.
- [ ] **Step 5: Commit.** Message: `Add Workflow node panels and Retro approvals`.
- [ ] **Step 6: Docs.** Add a "See and tune the workflow" section to `docs/bots.md` or `docs/workstreams.md`, plus a line in the README guides table. Commit with the message `Document the Workflow screen`.
