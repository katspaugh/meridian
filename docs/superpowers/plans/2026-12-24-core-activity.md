# Core owns agent activity (step 3) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One Rust process decides and stores what every agent terminal is doing, answers hooks in under 20 ms and shows a change in the sidebar in under 200 ms.

**Architecture:** A reducer without I/O (`state`) turns an event and the terminal's rows into new rows. It is first checked against Python on made-up events, then on the owner's real ones from the event log, then runs live beside Python without being used. Only after that do all writers of the activity tables move to it in one change. Python still takes the decisions it takes today (Manager, reviews, rules, checkpoints); it returns them to the core instead of writing them.

**Tech Stack:** Rust 1.100, `serde`, `serde_json`, `rusqlite` with the bundled SQLite; Python 3.9; Swift 6.2. No async framework.

**Spec:** `docs/superpowers/specs/2026-12-24-rust-core-design.md`, "Core" and step 3.

## Global Constraints

- **Shadow writes nothing Python owns.** Its database is `$MERIDIAN_HOME/shadow.sqlite`. With the core missing, stopped or stuck, hooks behave as they do today.
- **Gates stay strict.** The read-only question gate and the Linear key gate are judged before the core is asked, and refuse or ask the owner when they cannot judge.
- **One writer.** A table moves with all its writers in one change. Moving here: `activity`, `activity_reasons`, `agent_errors`, `manager_tools`, `agents`, `agent_sessions`, `codex_children`, `agy_terminals`, `workstream_terminals`, `closed_terminals`.
- **Going back works for one release.** The tables stay in `activity.sqlite` with their present columns and words; only tables and columns are added.
- The socket is `$MERIDIAN_HOME/core.sock`, mode 0600. One core per home, by a lock file. Protocol: JSON lines, first line `{"hello":1}` from each side; another version is refused with an error the app shows.
- Differences are logged by terminal id and field name, never with contents. The repository is public: no recorded event, private text or personal path is committed.
- `core/crates/state` and `core/crates/proto` have no I/O and no dependency beyond `serde` and `serde_json`. All crates except `host` pass on Linux too.

## Review Focus

1. The core dies or hangs while a hook waits: the tool call goes on, or to the owner if it needed a decision, within 2 s.
2. Two events of one terminal arrive out of order, or a `Stop` whose handoff took minutes ends after the next prompt: the newer turn's state stays.
3. The first snapshot with 1,300 terminals and 10 MB of rows: the app stays responsive, and later messages carry only what changed.
4. A new session in the same terminal (`/clear`, resume, relaunch): events of the old one change nothing.
5. The previous app version opens the database after the core has written to it: every state, reason and terminal is still right.

## Event sources

A source that does not reach the core is a permanent difference, so the plan covers all of them:

| Source | Where it writes today | Reaches the shadow through |
| --- | --- | --- |
| Claude hooks, subagents | `streams.hook`, `subagents.record` | event log |
| Antigravity hooks; its watcher (cancel, trust question) | `streams.agy_event`; `agy_session.watch`, `show`, `unpark` | event log; Task 4 adds the watcher |
| OpenCode plugin | `opencode_session.event`, `start` | event log; Task 4 adds `start` |
| Codex observer | `codex_session.observe`, `run` | Task 4 |
| Open, add, close, exit, reopen a terminal | `streams.py` 486–779, 1814, 1990–2039 | Task 4 |
| Reviewer terminals | `workstream_review.py` 570, 708 | Task 4 |
| Manager's own line; Linear reply | `manager.py` 200; `linear_workstreams.py` 233 | Task 4 |
| A terminal that vanished | `streams.mark_vanished` | Task 4 |

An unlisted writer shows itself: a line's `before` differs from the same terminal's previous `after`. The comparison reports that as `unrecorded`, and it counts as a difference.

## Parts and order

| Part | Tasks | Needs |
| --- | --- | --- |
| **A. Reducer** | 1, 2 | nothing |
| **B. Hook client** | 3 | nothing; types from Task 1's interface below |
| **C1. Recorded changes** (Python) | 4, first three steps | A |
| **C2. Core in shadow** (Rust, app) | 4, the rest; 5 | A; the line format above |
| **D. Take over** | 6, 7 | B, C and the shadow days |

`Sources/event_log.py` (merged) records real events as soon as the version with steps 1 and 2 is installed, so the days until C is ready are not lost.

---

### Task 1: Events and the reducer

**Files:** create `core/crates/proto/src/event.rs`, `core/crates/state/{Cargo.toml,src/lib.rs,src/claude.rs,src/agy.rs,src/opencode.rs}`; modify `core/crates/proto/src/lib.rs`.

**Interfaces — produces** (one line of `Sources/event_log.py` deserializes into `Line`):

```rust
pub struct Line { pub version: u32, pub time: f64, pub provider: Provider, pub terminal: String,
                  pub session: Option<String>, pub event: serde_json::Value,
                  pub seconds: Option<f64>, pub decision: Option<Decision>, pub handoff: Option<Decision>,
                  pub skipped: Option<Skipped>, pub untrusted: bool,   // what neither the event nor the rows show
                  pub before: Option<Rows>, pub after: Option<Rows>, pub failed: Option<String> }
pub struct Decision { pub state: Option<State>, pub detail: Option<String>, pub output: Option<serde_json::Value> }
pub struct Rows { pub activity: Option<Activity>, pub reason: Option<(String, Reason)>,
                  pub tool: Option<(String, String)>, pub agent: Option<Agent> }   // None: the row does not exist
pub enum Provider { Claude, Agy, OpenCode, Codex, Shell }
pub enum Skipped { Event, Turn }   // another process's event; a state that came after the turn had ended
impl Line { pub fn parse(text: &str) -> serde_json::Result<Line>; }   // half surrogate pairs become U+FFFD
// crate state
pub fn reduce(before: &Rows, line: &Line) -> Rows;
```

- [x] `reduce` follows `streams._hook`, `agy_event`, `agy_session.show`, `opencode_session.event`, `subagents.record` and the trigger `activity_reasons_follow`. A decision taken by Python comes in as `decision` or `handoff` and is not judged again. An event of another session returns `before`, except for the row of its subagent, which Python writes.
- [x] Unit tests, one per rule: `a_permission_request_needs_the_owner`, `a_tool_call_changes_only_the_tool_line`, `a_question_tool_needs_the_owner`, `a_notification_waits_while_meridian_reviews`, `a_finished_subagent_stays_finished`, `an_old_session_changes_nothing`, `a_new_state_drops_the_old_reason`, `a_stop_failure_is_an_error`, `an_unknown_event_name_changes_nothing`, `the_trust_question_hides_agy_states`.
- [x] Commit.

### Task 2: The same answers as Python

**Files:** create `scripts/probes/core_cases.py`, `core/crates/state/tests/{python.rs,cases.jsonl}`, `core/crates/state/src/bin/replay.rs`; modify `.github/workflows/test.yml`.

- [x] `core_cases.py` runs the real Python handlers with the event log on, in a temporary home, over every combination of provider, event name, starting state (each `State`, with and without a reason, reviewing or not), same or old session, main agent or subagent, and decision (none, Manager's, handoff's). Made-up texts only. It writes `cases.jsonl`; CI writes it again and fails on a difference, so Python and the reducer cannot drift apart unseen.
- [x] `python.rs`: for every line `reduce(before, line) == after`. Leaving one rule out of the reducer on purpose must fail it.
- [x] `replay FILE…` reads event log files and prints counts per provider and event name, then each difference as terminal id, event name and field names. Fields with a cut text are compared up to the cut. Lines with `failed` are counted, not compared. Events of one terminal that ran at the same time may explain each other's rows, but only with a value the reducer gives for the two together. Exit code 1 on any difference or `unrecorded` change.
- [x] A 50 MB file replays in under 5 s. Commit.

### Task 3: `meridian hook`

**Files:** create `core/crates/cli/{Cargo.toml,src/main.rs,src/hook.rs,src/gates.rs,src/spool.rs}`, `Tests/test_core_hook.py`; modify `build.sh`, `Package.swift`.

**Interfaces — consumes** `Line`, `Decision` from Task 1 (copy the file from this plan's interface if A is not merged yet; A's version wins). **Produces** `meridian hook KEY SESSION [question]`, reading a Claude hook event from stdin and answering on stdout exactly as `streams.py hook` does.

- [ ] `gates.rs`: the question gate (`question_gate`, `question_tool_decision` with its whole command parser) and the key gate (`manager.key_access`, `LINEAR_KEY`). A gate that fails prints `ask` for `PreToolUse`, as now.
- [ ] `Tests/test_core_hook.py` feeds every tool call from `test_researcher.py` and `test_manager.py`, and 5,000 generated shell commands, to both programs: the answers are equal. Any difference that allows more than Python is a failure of the task, not a note.
- [ ] After the gates it sends the event to the core and waits at most 2 s for `{"done":output}` or `{"python":true}`. For the second answer it runs `streams.py hook` with the same stdin and passes the result on. No core: an event that needs no answer goes to `$MERIDIAN_HOME/spool/<time>-<pid>.json` (written under another name first, 0600, at most 10,000 files); one that needs an answer runs Python as today.
- [ ] Until part D nothing calls it: `settings()` keeps the Python command. Test the built binary against a stand-in core that answers, is silent, closes the socket, and sends half a line.
- [ ] Measured with 200 calls each, at a stated load: whole process p95 under 20 ms with an answering core. Commit.

### Task 4: The core and its store

**Files:** create `core/crates/core/{Cargo.toml,src/lib.rs,src/store.rs,src/server.rs,src/shadow.rs}`; modify `Sources/event_log.py` and the writers in "Event sources".

**Interfaces — produces** `meridian serve [--shadow]`; `Store::open(path)`, `Store::apply(&mut self, line: &Line) -> Result<Vec<Changed>>` (event, rows and changes in one transaction); messages `{"snapshot":[…]}` once, with every terminal's rows, then `{"changed":[…]}`; `event_log.change(bridge, source, key)`, a context manager that records a write which is not a hook, with `before` and `after`.

- [x] Wrap every remaining writer in `event_log.change`. A test lists the statements that write the moving tables (as `test_generated_states.py` does for state words) and fails when one is outside a recorded change.
- [x] A recorded change is a line of the same log: `provider` is `"meridian"`, `source` names the writer (`"open-terminal"`, `"codex"`, …), `event` is `{}`, and `before` and `after` are the terminal's rows as in every other line. It is written only when the rows differ, only after the write was committed, and not inside an `Entry` for the same terminal, whose own `after` holds it. The reducer does not judge such a line: the shadow compares `before` with its own rows, which finds a writer that is not recorded, and then takes `after`.
- [x] The rows of a line are those of `activity`, `activity_reasons`, `manager_tools` and `agents`; for these four the test demands a recorded change. It lists the writers of the other six moving tables by name, so that a new one is noticed; they move in Task 6.
- [x] `serve --shadow` follows the event log files from its saved position, applies each line to `shadow.sqlite` from its **own** rows, not from the line's `before`, and compares with `after`. So a mistake carries on until it is explained. New terminals start from their first `before`.
- [ ] An event of `meridian hook` is applied once. Its message and its spool file carry the same `id` (`<time>-<pid>`), and a hook that got no answer within 2 s spools an event the core may already have. So `apply` stores the id in the same transaction and ignores one it has. When Python answers instead of a silent core, the event it sends must carry that id too (Task 6).
- [x] Differences go to `$MERIDIAN_HOME/shadow.log` as time, terminal id, event name, field names. `meridian shadow-status` prints the days compared, events, differences, and the start of the current run without an unexplained one.
- [x] Kill it at each step of `apply`, 100 times: after a restart no event is missing or applied twice.
- [x] Idle: under 0.5 % of one CPU core over one minute, with a real-sized home. Commit.

### Task 5: Shadow in the app

**Files:** modify `Sources/watch.py` or the app's start (whichever owns the child today), `Sources/app_settings.py`, `build.sh`, `scripts/probes/watch_app_real_size.py`.

- [x] The app starts `meridian serve --shadow` and starts it again at most once a minute. Its absence changes nothing the owner sees.
- [x] One line in Settings: days compared, differences.
- [x] The real-size probe passes with the shadow running. Commit.

**The shadow days start here.** Before them, `replay` runs over all events recorded so far. The core may take over after two days without an unexplained difference. Any unexplained difference starts the count again, and so does the fix of a mistake in the reducer. Python stays available as the fallback throughout: during these days it alone writes and answers, and after Task 6 the previous app version, which works without the core, can be started again on the same database.

### Task 6: The core takes over the tables

- [ ] `settings()` starts `meridian hook` in new sessions. Running sessions keep the Python command, which now sends its event to the core.
- [ ] Every writer from "Event sources" sends an event or command to the core instead of writing. Python that takes a decision (`manager.review`, `capture_handoff`, `scoped_rules`) returns it. The test from Task 4 now allows no writer in Python.
- [ ] What `PostToolUse` does besides the state (links, pipelines) runs in Python after the hook has been answered. The core asks Python for the answer only when the project has a scoped rule, as the OpenCode plugin does.
- [ ] The core becomes the owner of the schema number. The previous app version reads and writes the database after it: checked on a copy of real data. Commit.

### Task 7: The app reads from the core

- [ ] `SnapshotFeed.swift` connects to the socket. Terminal rows come from the core. The other parts of a workstream's row (tasks, reviews, links, pull requests, Manager) still come from `watch.py`, now a child of the core, until steps 4 and 5 move them; the core merges them and sends one feed.
- [ ] The app shows the last snapshot while it connects again, and an error only after 10 s.
- [ ] Measured in an isolated app with real-sized data: hook p95 under 20 ms, state to sidebar p95 under 200 ms, core idle under 0.5 % of one CPU core, at a stated load. Commit.

## Before the installation

The owner's push to `main` is the consent to install. After it: Claude, Codex, Antigravity, OpenCode and a shell are each opened, asked something, quit and opened again; a permission prompt, a question, an error and a finished turn each show the right state and notification; the core is killed once; the previous version is started once on a copy.
