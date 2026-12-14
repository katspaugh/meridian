# Retro Learns From Successes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Retro also receives workstreams that passed review by the second round and were merged by the owner. From these it may propose positive project rules backed by at least two such workstreams.

**Architecture:** A new `retro.successes(...)` query finds each qualifying stream's passing first-round review id.
`build_input` adds those streams as `successes`, reusing that review id as the evidence key and as the `retro_assessed`
row, so no new table is needed. `accept` treats them as known evidence. The proposal UI labels them.

**Tech Stack:** Python 3 bridge (`Sources/retro.py`, `unittest`), SwiftUI (`Sources/WorkflowPanels.swift`, `Sources/WorkflowModel.swift`).

**Spec:** `docs/superpowers/specs/2026-12-11-ready-to-merge-and-retro-successes-design.md`, section 2.

## Global Constraints

- A success is a stream whose complete review rounds reach `passed` by round 2 at the latest. Rounds are counted per
  stream, across all owner terminals, oldest first (amended by the owner on 2026-12-11; it was first-pass only). Use
  `workflow_scores.round_result` semantics: every reviewer `Passed`, rounds with `Queued`/`Reviewing` are not complete.
  The success's review id, which is also its evidence key, is the id of that passing round.
  The stream must also be in `workflow_data.merged_streams(db, None, viewer, review_buddy_streams)`.
- Free text is wrapped with `manager.untrusted`. The request is capped at `MAX_FINDING` characters, the owner prompt at 500.
- Projects that appear only in successes must still get `rules`, `_bases["rules"]` and `rejected_rules`. Otherwise
  `accept` silently drops their positive rules. Extend `affected` in `build_input` with success projects.
- At most `MAX_SUCCESSES = 30` successes per run, newest first.
- Successes never count toward the early-run threshold (`unassessed`). Do not change `OPEN_ROUNDS`.
- Existing guards stay: at least 2 distinct streams of evidence, no repeats of rejected, pending or current rules, owner approval.

## Review Focus

- A stream reviewed, sent back, then passed is **not** a success. Test it in Task 1.
- A merged PR by someone other than the viewer, or a Review buddy stream, is not a success. Test it in Task 1.
- A success already in `retro_assessed` is not resent. A run that errors leaves it unassessed. Test it in Task 1.
  Amended 2026-12-14: a read success is resent for 30 days after its first reading, but only new input starts a consult (see the spec).
- A run with only successes, and no findings or blockers, still consults the agent. Test it in Task 1.
- A missing or unreadable `handoff.json` drops that success instead of failing the run. Test it in Task 1.

---

### Task 1: Successes in Retro's input and evidence

**Files:**
- Modify: `Sources/retro.py`:
  - `ROLE`;
  - `build_input` (~line 103);
  - `accept` (~line 164);
  - the `run` guard `if data["findings"] or data["blockers"]` (~line 238).
- Test: `Tests/test_retro.py` (extend `RetroFixture`)

**Interfaces:**
- Produces: `successes(db, viewer: str, exclude: set[str], limit: int) -> list[tuple[int, str, str]]`, defined in `retro.py`.
  - Returns `(review_id, stream, owner)`, newest first.
  - Skips review ids already in `retro_assessed`.
- Produces: an input key `successes`, a list of dicts with these fields:
  - `review`, `stream`, `project`;
  - `implementer` = `{provider, model}`, the same shape as findings;
  - `request` (wrapped);
  - `owner_prompt` (wrapped, or `""`).
- `owner_prompt` is the oldest `manager_prompts.text` still kept for the review owner's terminal. Meridian keeps only
  the 30 latest prompts per project, each truncated to 500 characters. So this is often empty for older streams, and
  it is not guaranteed to be the stream's first prompt. The request text is the primary signal.
- Produces: evidence rows `{"stream", "review", "kind": "success"}` for success evidence. Findings and blockers keep `{"stream","review"}`.
- Consumes: `workflow_data.merged_streams`, `workflow_data.VIEWER`, `manager_reviews.STREAMS` (Review buddy streams).

- [ ] **Step 1: Write failing tests** in `test_retro.py`. Seed `workstream_reviews` and `workstream_reviewers`, `pr_merges`, the viewer setting and `handoff.json` packets.
  - `test_first_pass_merged_stream_is_a_success`: `build_input(...)["successes"]` has one entry. It carries the request text and the provider.
  - `test_rejected_then_passed_is_not_a_success`
  - `test_unmerged_or_other_author_or_review_buddy_is_not_a_success`
  - `test_success_is_sent_once` (superseded 2026-12-14 by `test_success_stays_for_the_window_but_only_new_input_consults`: a read success is resent for 30 days, and only new input consults): after a successful `run(manual=True)`, the review id is in `retro_assessed`. After a failing consult it is still pending.
  - `test_success_only_run_consults`: no findings or blockers, two successes. The mocked consult is called once.
  - `test_success_only_project_rule_is_accepted`: a project with successes and no findings or blockers. A
    `project_rule` citing two of its successes is accepted, and `_bases["rules"]` contains that project.
  - `test_positive_rule_needs_two_success_streams`:
    - `accept` with evidence of one success stream → `None`;
    - two success streams → a row whose evidence items have `kind == "success"`.
  - `test_unreadable_packet_skips_success`
- [ ] **Step 2: Run and see them fail.**
  Run: `python3 -m unittest Tests.test_retro -v`
  Expected: new tests FAIL (`KeyError: 'successes'` or `AttributeError: successes`).
- [ ] **Step 3: Implement.**
  - Add `successes`. In `build_input`, add `successes`, extend `_assessed` with their review ids, and add their projects to `affected`.
  - In `accept`, add success keys to `known` and tag their evidence `kind="success"`.
  - Change the `run` guard to `findings or blockers or successes`.
  - Append one sentence to `ROLE`:
    > You may also propose a positive project rule when the same practice appears in at least two separate successful workstreams; cite their review ids as evidence.
- [ ] **Step 4: Run tests.**
  Run: `python3 -m unittest Tests.test_retro Tests.test_workflow_scores Tests.test_workflow_data -v`
  Expected: all PASS, skipped count unchanged from `main`.
- [ ] **Step 5: Commit.** `git commit -m "Let Retro propose rules from first-pass merged workstreams"`

### Task 2: Label success evidence in the Workflow panel

**Files:**
- Modify: `Sources/WorkflowModel.swift` (`RetroEvidence`): add `let kind: String?`.
- Modify: `Sources/WorkflowPanels.swift:625` (`EvidenceLinks` label): for `kind == "success"`, the suffix is `" · passed review by round 2, merged"`.
- Docs: `docs/bots.md`, the Retro paragraph in "See and tune the workflow". One sentence: Retro also reads workstreams that passed review by the second round and were merged, and can propose rules from what they did well.

- [ ] **Step 1: Implement.** Then run `swift build 2>&1 | tail -5`. Expected: `Build complete!`
- [ ] **Step 2: Commit.** `git commit -m "Show success evidence on Retro proposals"`

### Task 3: Live verification (standing rules)

Do this on the epic branch after both sub-workstreams merge, never from a sub-workstream: two parallel installs would
overwrite each other's bundle. A sub-workstream may run Step 2 read-only against the owner's data. It hands off
Steps 1 and 3 as unverified.

- [ ] **Step 1: Install.** `./build.sh`, then install to `/Applications`. Record:
  - the `shasum` of the binary against the installed one;
  - `diff -r` of `Contents/Resources`;
  - the process start time after the swap.
- [ ] **Step 2: Inspect real input.** On the owner's real data, print the input Retro would send:
  `python3 -c` calling `retro.build_input(bridge, 0)`, with output limited to `successes`.
  Show at least two real successes, or state plainly that the history has fewer.
- [ ] **Step 3: Run Retro from the app.** Click **Run now** on the Retro node. Paste the resulting proposals, or "no proposals". Screenshot any success-backed proposal showing the new evidence label.
- [ ] **Step 4: Gaps.** List anything unobserved as unverified in the handoff.
