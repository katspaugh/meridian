# Shared states and CI (step 2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** States are defined once, in Rust, and every pull request runs all tests.

**Architecture:** The crate `core/crates/proto` holds the definitions and a generator. The generated Swift, Python and JavaScript files are committed, so building the app needs no generator run. A workflow checks that they are current and runs the Python, Swift and Rust tests.

**Tech Stack:** Rust 1.100 (`serde`, `serde_json`), GitHub Actions, Python 3.9, Swift 6.2.

**Spec:** `docs/superpowers/specs/2026-12-24-rust-core-design.md`, "Shared states" and step 2.

## Global Constraints

- Nothing the owner sees changes: same words, colours, order and notifications.
- The database keeps its present words. `activity` keeps its five columns, because old and new code insert into it by position.
- Going back to the previous app version keeps working: only new tables, through a numbered migration in `Sources/activity_schema.py`.
- No secrets in the workflow. It runs with `permissions: contents: read` on `pull_request` and on pushes to `main`, with actions pinned by commit.
- The tests must not reach GitHub, Linear or a real agent.

## Review Focus

1. A state word this version does not know, written by a newer Meridian: shown as it is, never a crash.
2. A row written by the previous version, without a reason: judged as today, by its text.
3. A reason left over from an earlier state of the same terminal: ignored.
4. A test that passes only on the owner's Mac (its Python, its installed agents, its login): it fails or is skipped in CI with a reason that is printed.
5. A pull request whose workflow is still running or has failed: `substream-merge` refuses it.

## Files

- Create `core/crates/proto/src/{lib,state}.rs`, `core/crates/proto/src/bin/generate.rs`; `core/Cargo.toml` with `members = ["crates/*"]` if step 1 has not merged it yet
- Create, generated: `Sources/GeneratedStates.swift`, `Sources/generated_states.py`, `Sources/opencode-plugin/generated_states.js`
- Create `.github/workflows/test.yml`, `Tests/test_generated_states.py`
- Modify `Sources/activity_schema.py`, the 18 Python files, 11 Swift files and the plugin that compare state words, `Package.swift`, `build.sh`

---

### Task 1: CI for what exists

- [ ] `.github/workflows/test.yml` with three jobs: `python` (macOS, `/usr/bin/python3`, helpers from `scripts/helpers.sh`, `scripts/test_parallel.py -j 3`), `swift` (macOS, `swift build` and `swift test`), `core` (Linux and macOS, `cargo fmt --check`, `cargo clippy -- -D warnings`, `cargo test --locked`; it passes with nothing to do while `core/` is missing). Caches for the helpers, SwiftPM and cargo.
- [ ] Run every job on the sub-workstream's own pull request branch. For each test that fails only there, fix the test's hidden dependency; skip only what needs a real agent or login, with the reason in the skip message. List the skipped tests in the pull request.
- [ ] Each job finishes within 15 minutes. Commit.

### Task 2: The definitions and the generator

**Interfaces — produces in Rust:**

```rust
pub enum State { NeedsYou, Working, Ready, Review, Offline, Queued, Answered, Done }
pub enum Reason { Question, Permission, Error, Limit, Reviewing }
impl State { pub const ALL: &[State]; pub fn word(self) -> &'static str }   // "Needs you", …
```

First collect the words that are compared today (`grep` for each quoted word in `Sources`), and add to `State` or a second enum any that the list above misses, such as review results. A word that only appears as a label for people stays where it is.

**Produces in the others:** Python `class State(str)` constants (`State.NEEDS_YOU == "Needs you"`), `Reason`, `STATES`; Swift `enum AgentState: Equatable` with `init(word: String)` and `.unknown(String)`, `enum StateReason: String`; JavaScript `State`.

- [ ] Failing tests: `every_word_is_unique`, `the_generated_files_are_current` (generates in memory and compares with the files), Python `test_words_match_the_database` against `Tests/activity_schema_v0.sql` rows, Swift `unknownWordsArePreserved`.
- [ ] `cargo run -p meridian-proto --bin generate` writes the three files. CI runs it and then `git diff --exit-code`. Commit.

### Task 3: Python and the plugin use them

- [ ] Failing test `test_no_state_word_is_a_literal`: parses each `Sources/*.py` except the generated one and fails on a compared, assigned or SQL-embedded state word. SQL gets it as a parameter or from a constant. `index.js` is checked the same way with a regular expression.
- [ ] Replace file by file, with the module's own tests after each. No behaviour changes: the present tests pass without edits to their expected words. Commit per group of files.

### Task 4: Swift uses them

- [ ] The rows decode `state` as `AgentState`. Every `switch` over it is complete; `.unknown` behaves as an unrecognised word does today.
- [ ] Failing test: a scan like Task 3's over `Sources/*.swift`. `StreamStatus` keeps its order and its results: a table test over every state, reason and pull request case gives the same status before and after (record the table from the commit before).
- [ ] `swift test`, commit.

### Task 5: Reasons instead of reading the text

**Interfaces — produces:** migration 2 with `CREATE TABLE activity_reasons (id TEXT PRIMARY KEY, detail TEXT NOT NULL, reason TEXT NOT NULL)`; `streams.set_state(db, key, state, detail, reason=None)`; `streams.reason(db, key, detail) -> str | None`. A reason counts only while its `detail` is still the row's `detail`, as `agent_errors` works today, so an older version's write makes it invalid by itself.

- [ ] Failing tests: each present reader of the text (`ERROR_DETAILS` and `agent_errors` for `failed`, the "Meridian is " and "The manager is " prefixes in the notification hook, `CAPTURE_ERROR` in `workstream_review.prompt_state`) gives the same answer from a reason; a row without a reason gives today's answer from the text; a stale reason is ignored.
- [ ] Fill the table from `agent_errors` in the migration and leave `agent_errors` in place for the previous version, which still writes and reads it.
- [ ] `Tests/activity_schema_v0.sql` and the version 1 pin stay as they are; add the version 2 layout beside them. Upgrade a copy of the owner's database with `scripts/probes/activity_schema_live.py`: all rows the same.
- [ ] Full suite, commit.

### Task 6 (epic, not the sub-workstream): Merge and verify

- [ ] `substream-merge` on this pull request waits for the new checks and then merges, with the installed fix from 3f851cd.
- [ ] With the owner's agreement, install together with step 1 or after it. Compare the sidebar's rows from the old and the new bridge on the live data, read-only: equal apart from the new field.
