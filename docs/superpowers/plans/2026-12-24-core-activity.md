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

1. The core dies or hangs while a hook waits: the tool call goes on, or to the owner if it needed a decision. It waits for the core at most 1 s in all (Part D).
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

Since pull request 1 of part D all of them write through `Sources/activity_writes.py`. An unlisted writer shows itself: a line's `before` differs from the same terminal's previous `after`. The comparison reports that as `unrecorded`, and it counts as a difference.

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

**The shadow days start here.** Before them, `replay` runs over all events recorded so far. The core may take over after two days without an unexplained difference. Any unexplained difference starts the count again, and so does the fix of a mistake in the reducer. (On 2026-12-25 the owner ended the two days early: the core takes over that day, if the comparison is clean when it does.) Python stays available as the fallback throughout: during these days it alone writes and answers, and after Task 6 the previous app version, which works without the core, can be started again on the same database.

### Part D in four pull requests

At no merged commit has a table two writers.

| Pull request | What | When |
| --- | --- | --- |
| 1 | `Sources/activity_writes.py`: every Python write of the ten tables as a named command. Python stays the writer. | at once |
| 2 | The core's owner mode, started by nothing | at once |
| 3 | The switch: the commands go to the core, for all ten tables | after a clean comparison |
| 4 | The app reads from the core | after a clean comparison |

**One owner, known to all.** Hooks, observers and the core start at different times, so a file that each reads at its own start could give two writers. The present owner, `python` or `core`, is a row of `activity.sqlite`, read in the transaction of each write: `activity_writes` refuses to write while the core is the owner, and the core while Python is. The file in the data folder only asks for a switch, which the core or the app makes at its start, in one transaction.

**Processes of the previous version** are the one exception. Codex and Antigravity observers that already run hold the old code in memory and write directly until their terminal ends. They must never see an error from SQLite, because they end the owner's agent on one. So the tables stay as they are, and the core keeps no rows in memory: it reads them in each transaction and notices other writers by `PRAGMA data_version`.

**Time.** The limit is on waiting for the core, not on Python's decision: 1 s for the whole hook, and after the first silence it does not wait again. A decision that needs Python then runs as long as it does today, because on a loaded Mac Python alone can take seconds. If Python fails or cannot start, a call that needs a decision goes to the owner, also when only `substreams.guard` would have judged it; it never passes. An event that needs no decision is spooled, and the hook ends.

**A late event**, after which a newer turn began, changes no state.

### Task 6: The core takes over the tables

Pull request 1:

- [x] Each command of `activity_writes.py` is a transaction of its own and returns what its caller branches on. A step that also writes other tables says which goes first, so that a process killed in between leaves nothing that is lost or stuck. `test_recorded_changes.py` fails for a write of these tables anywhere else.
- [x] The line "Meridian is reviewing…" is an event of its own in the log (`source` `"manager"`), although a hook writes it: that hook can run for minutes, and the prompt's notification finds the line meanwhile. `scripts/probes/reviewing_line.py` shows it.

Pull request 2:

- [x] `meridian serve` as the owner: the commands, an event applied once by its id, the spool read at the start and while it runs, late events, and a kill at each step. Version 4 of the schema only on top of version 3, so that Python's migrations have run. The file `activity-owner` in the data folder, `core` or `python`, asks for the switch.
- [x] Tests: an observer of `5ecbd5b` writes while the core does; the previous app version reads and writes a copy of real data after the core (both by hand, with `scripts/probes/previous_version.py`). `core_commands.py` generates the commands' cases from Python's, and CI fails when either side changes alone (`owner_mutations.py`). Recorded events go through the owner (`owner_replay`).

Pull request 3:

- [x] `settings()` starts `meridian hook` in new sessions. Running sessions keep the Python command. It sends its event to the core first, as `meridian hook` does, and the core stores what the event says by itself together with it. Their settings are from before the switch, though, so where even Python cannot start, their tool calls pass, as they did before.
- [x] The commands of `activity_writes.py` go to the core. It is the only place that may still write itself, while Python is the owner. Python that takes a decision (`manager.review`, `capture_handoff`, `scoped_rules`) returns it.
- [x] The core asks Python for every answer that Rust does not have, and not only when the project has a scoped rule: `substreams.guard` (merges, pushes and bases of a workstream with a parent or sub-workstreams), one-off approvals (`manager_store.approved`), `AskUserQuestion` and `ExitPlanMode`, `PermissionRequest` and `PermissionDenied`, `Stop`, `SessionStart`, `UserPromptSubmit`, and the planned reminder at `PostToolUse`.
- [x] When Python answers instead of a silent core, its event carries the hook's id, so that the spooled one is not applied again.
- [x] A switch in both directions while hooks are writing loses and repeats nothing. No hook waits for a lock of the spool. Who leaves a file there looks at the owner again and takes it back when that is Python; the core looks into the spool again once Python owns the tables; and the core renames a file before it reads it, so only one of the two has it. Python does not write again what the core has already written for the same hook, and whoever owns the tables at a hook's end finishes its line.
- [x] The way back needs no event that can be applied: one that fails each time is set aside as `.unreadable`. A database of version 4 without the event log, as the first core made it, gets the log.
- [x] What could not be stored is an error to the hook, not an answer, so the hook leaves it in the spool.
- [x] The way back is one button in the settings, “Give agent activity back to Python”: it writes the file `activity-owner` and starts the core again, which empties its spool, makes the switch and ends. The other button lets the core take over again. `scripts/probes/switch_app.py` presses both in a copy of the app while hooks write, by the new command and by that of sessions from before the core, once with a killed core, and quits and starts the app between them. It also compares the event log with the hooks that ran.
- [x] Before the handoff, every event recorded so far goes through the running owner and the bridge's own code (`scripts/probes/owner_day.py`), with no unexplained difference from Python's rows.
- [x] A hook program that is missing, half written or broken holds the tool call: the command in `settings()` ends with status 2, the only one that Claude Code takes as a refusal. A bridge that is missing, empty or broken holds it too: a call passes only when Python has said that it came to the end of its judgement. `scripts/probes/hook_gate_live.py` checks both with the real CLI.
- [x] A real Claude Code session with the core as the owner, by the new command and by the old one: each event has its line, and the terminal shows the end (`scripts/probes/core_live.py`). In a terminal of a copy of the app Claude's own permission prompt is answered by keys, once yes and once no, and the buttons switch the owner three times while Claude works in a turn (`scripts/probes/owner_live.py`). After a no Claude sends only `Interrupt`, with the reason `permission_denied`. Meridian asks for that event from Claude Code 2.1.335 on, and the terminal is then Ready: “Turn interrupted.” So it is after Esc or Ctrl+C in a running turn (the reason `stop`), unless a prompt came while the turn ran: Claude may go on with that one, and no event says so. After a refusal it does go on with all queued prompts at once, and the terminal is then Working, until a second refusal in that turn (`scripts/probes/refused_live.py`). When Claude had taken that prompt into the turn before, it stops, and the terminal is Ready: the hook of the `Interrupt` finds in Claude's transcript that nothing waits (`Sources/claude_queue.py`). That format is not documented, so any doubt leaves the terminal Working, and `scripts/probes/claude_queued.py` checks it with each new version of the CLI. A `SessionStart` with the source `compact` in a turn changes nothing; `scripts/probes/compact_live.py` shows both in a copy of the app.
- [x] When an event gives its state by itself (`owner::tells`), the core stores both in one transaction before it leaves the event to Python, whose checkpoint and context can take seconds. Python's repetition of that state then changes nothing; what it decides otherwise still does.
- [x] The agent's context, the prompt's checkpoint and the Manager's note of a prompt ask no bd. They read the list that the app saved (`beads.known`), with a line that says so when it is old or missing, and the metadata that the launch kept (`beads.known_metadata`).

- [x] The core writes the event log while it owns the tables, with the fields, limits and file permissions of Python's (`core/crates/core/src/log.rs`). An event's line is stored with the event in one transaction and goes to the file once it is whole, so each event has exactly one, also a `Notification`, a subagent's event, a refused call, and one whose hook or core is killed. A killed hook's line says `"failed": "Killed"`. A line that waited while no core ran is written however old it is; one is dropped only when the log cannot be written and its event is over 24 hours old. `Tests/test_core_log.py` compares the lines with those that Python writes for the same events, and `owner_day.py` checks them for every recorded event.
- [x] A hook that is killed before its row is written loses no event that it has sent. `scripts/probes/killed_hook.py` shows what a killed hook leaves with the version before the core, which is no line and a tool or state that nothing explains, and with this one. A killed `Stop` leaves the terminal as it was, now with a line: only Python can say from the reply what the end of a turn means.

One unrecorded change of the comparison stays unexplained: a tool row that the event of 2026-12-25, 08:37:57 UTC found and no line gives. On 2026-12-26 the owner accepted it as unexplained, so it no longer holds up the switch. Pull request 3 is merged only after its review, the fixes and green CI.

### Task 7: The app reads from the core

Pull request 4. 200 ms cannot be met through `watch.py`, which looks every 0.5 s and then builds every row. So the part of a row that depends on the activity tables moves to Rust, and only that part.

Built is `meridian feed`, a child of the app, and not yet a feed of the core over its socket. It runs `watch.py` as its own child and passes its lines on. It looks every 50 ms whether the database has changed (`PRAGMA data_version`), and then puts the state, detail, reason, tool line and subagents from the tables into the rows and sends those that changed. This way the sidebar needs neither a running core nor the core as the owner: it stays as fast when the tables are given back to Python, when the core is dead, and while it starts. Without the program the app runs `watch.py` itself, as before.

What that costs: the app does not connect to `core.sock` yet, and a second process reads the database. The rules are a crate of their own, `meridian-feed`. In part L or M `meridian serve` uses it, and in the app only the source of the lines changes.

- [x] `SnapshotFeed.swift` runs `meridian feed`. The state, detail, reason, tool line and subagents of a terminal come from the tables. The rest of a workstream's row (tasks, reviews, links, pull requests, Manager) still comes from `watch.py` until steps 4 and 5 move it. Each of its rows gets the tables' part anew, so a late one brings back no older state.
- [x] Shared cases for the part that moves are generated from Python's answers, as `cases.jsonl` is (`feed_cases.py`), and fail when either side changes alone (`feed_mutations.py`).
- [ ] Links and pipelines run after the hook has been answered. Until then they run inside the `PostToolUse` hook, which takes as long as before the core. Its test: the work still happens when the process dies right after answering. Left for parts I and J.
- [x] The app shows the last snapshot while the feed comes back, and an error only after 10 s.
- [x] Measured in an isolated app with real-sized data (`feed_app.py`): state to sidebar p95 under 200 ms, core idle under 0.5 % of one CPU core, hook p95 under 20 ms for the events that the core settles alone.
  Seen so far only in that copy, with made-up hook events. The installed app, real agents and the notifications are not tried yet: see the steps below.
- [ ] Hook p95 under 20 ms for `PreToolUse` and `PostToolUse`. Not met: Python judges them until parts I and J.

## Before the installation

The owner's push to `main` is the consent to install. After it: Claude, Codex, Antigravity, OpenCode and a shell are each opened, asked something, quit and opened again; a permission prompt, a question, an error and a finished turn each show the right state and notification; the core is killed once; the previous version is started once on a copy.
