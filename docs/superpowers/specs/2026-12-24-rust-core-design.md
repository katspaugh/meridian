# A Rust core for Meridian: design

Date: 2026-12-24. Status: approved by the owner on 2026-12-24. Stage 1 is `2026-12-23-live-state-design.md`.

## Why

Stage 1 removes the cost of polling. It does not change who may write state. Today every bridge call, hook and timer is its own Python process, and each one opens `activity.sqlite`, decides something and writes. The result:

- **Correctness.** Order depends on which process gets a lock first. A refresh also writes. An outside action (a comment, a merge, a message to an agent) that is cut off halfway leaves no record of whether it happened.
- **Maintainability.** The words `"Needs you"`, `"Working"` and the others steer logic in Python, Swift and JavaScript with no shared definition. Agent-specific branches (`provider == …`) are in 8 Python and 7 Swift files. `streams.py` is 2,464 lines.
- **Terminals.** `dtach` passes on new output only. A newly opened view of a quiet program is blank, so the app changes the window width to force a redraw, seeds mouse modes for Codex and keeps 24 live surfaces in memory.
- **Other platforms.** Nothing can run without macOS, the app and Python.

## What the owner decided

- Rebuild fully, in steps, with the core in Rust. Install Rust on this Mac (done: 1.100.1, no change to the shell profile).
- Keep Beads. Its backend stays Dolt, because `bd` 1.3.4 has no SQLite backend.
- Borrow from Stencil's Tern (MIT) where it helps.
- The five steps below, in this order.
- Old records may be deleted, as described under "Old data".

## Goals

1. One process decides and writes state. Everything else sends it events or commands.
2. A terminal opens with its content, at once, whatever the program is doing.
3. An outside action is done once, or is shown as unfinished, also after a crash.
4. States, events and commands are defined once. Swift and Python code for them is generated.
5. Adding an agent CLI means adding one adapter.
6. The core and the session host build and pass their tests on Linux from step 2, when the first CI exists.
7. At the end the app ships no Python, and nobody needs the Command Line Tools for it.

Measured targets, on the owner's Mac with many agents running:

| What | Now | Target |
| --- | --- | --- |
| Content visible after a terminal opens | never, for a quiet program that ignores resizes | under 100 ms |
| A hook that needs no decision, whole process | 0.12–0.36 s to start Python and load the bridge alone | under 20 ms, p95 |
| A state change reaches the sidebar | under 1 s after stage 1 | under 200 ms, p95 |
| The core when nothing happens | — | under 0.5 % of one CPU core |

## Non-goals

- Replacing Beads, SwiftUI or Ghostty.
- A Linux or Windows app. This stage makes one possible; it gets its own spec when wanted.
- Remote access to the core. It listens on a local socket only.
- New features or a new look, apart from terminals that open with their content.

## Anti-goals

- **A long period in which nothing ships.** Every step below can be installed alone, and the app works after each one.
- **Two writers of the same data.** At each moment a table belongs either to Python or to the core.
- **Weaker gates.** The read-only question gate and the Linear key gate deny when the core is down.
- **Ending a running agent.** No update of the app, the core or the host stops a program in a terminal.

## Approaches considered

1. **Replace piece by piece, host first (chosen).** The session host is independent, small and visible to the owner. The core then takes over one group of tables at a time. The 20,000 lines of Python tests describe the behaviour to keep.
2. **Write the whole core, then switch.** Cleaner code sooner, but months without a release, and all differences appear on one day.
3. **Take Tern's daemon.** 28,500 lines tied to its windows, plugins and remote access. We would own a fork of someone else's product.
4. **A Python daemon first, Rust later.** Quicker to start, but the central part would be written twice.

## Parts

```
Meridian.app (Swift) ──┐                      ┌── meridian-host ── PTY ── claude
hooks: meridian hook ──┼─ socket ─ meridian ──┼── meridian-host ── PTY ── codex
agents: meridian … ────┘          (core)      ├── bd, git, gh, Linear
                                  SQLite      └── streams.py, until it is empty
```

- **`meridian-host`**: one small process per terminal, in place of `dtach`. It knows nothing about workstreams.
- **`meridian`**: one binary. `meridian serve` is the core. Everything else (`meridian hook`, `meridian tell …`) is a short-lived client of it.
- **Crates** in `core/`: `proto` (types, no I/O), `state` (the reducer, no I/O), `core` (store, socket, effects, adapters), `host`.

### Session host

- One process per terminal, as today, so a crash costs one terminal. It holds the PTY and the screen, using `libghostty-vt`, the terminal core of Ghostty itself.
- It speaks dtach's socket protocol on the same path. `DtachConnection`, `dtach -p` and running dtach sessions keep working. Old sessions stay on dtach until they end.
- A client attaches and sends its size, as `DtachConnection` does now. The host waits for the size, then answers with the screen as ordinary terminal output (scrollback, both screens, styles, modes, cursor; wrapped lines whole), then passes on new output. The width trick, the Codex mouse seed and the 24-surface limit go once no dtach session is left.
- With no view attached, the host answers the program's terminal queries. With a view attached, the view does, as now.
- Scrollback is limited to 10 MB for each terminal and is compressed after 10 idle seconds.
- It can replace itself with a newer binary and keep the program, screen and connections. Meridian never does this by itself on an update: a running host simply stays on its version. It is there from the first version because it cannot be added to hosts that already run.
- Inline images are not part of the restored screen.

### Core

- **One owner.** `meridian serve` is the only writer of the tables it has taken over. It starts on demand, from the app or a hook, and a lock file allows one. It runs while the app is open or a terminal lives. Its state is in SQLite, so restarting it loses nothing, and an app update restarts it.
- **Events in, effects out.** The centre is one function without I/O: `(state, event) → (changes, effects)`. An event is a hook, a program's exit, a pull request change, a Beads change, a timer or an owner's action. Changes, the event and the effects are stored in one transaction. Reading never writes.
- **Effects are stored before they run.** Each has a unique key, an attempt count and a result.

  | Effect | How it is not done twice |
  | --- | --- |
  | GitHub comment | the comment carries its key in a hidden marker; look for it before a retry |
  | Merge | `--match-head-commit`, and the pull request's state is read first |
  | Linear comment or issue | created with an id that Meridian chose |
  | Message typed into an agent | never repeated by itself; if the result is unknown, the workstream says so |
  | Review, bot run | the running process is found by its key |

- **Hooks.** `meridian hook` first evaluates the two owner gates itself, without the core. If the core does not answer, an event that needs no answer is written to a spool folder and read at the next start. A call that needs a decision goes to the owner.
- **Owner-only commands.** The core asks the kernel who is on the other end of the socket (audit token, executable path and code signature of the app). Agents cannot approve their own requests. This replaces `called_by_app()`.
- **Agents.** One adapter each for Claude, Codex, Antigravity, OpenCode and the plain shell: how to start and resume it, how its events map to ours, and what it can do (subagents, questions, peer messages, usage).
- **Beads.** The core is the one reader of the full list, with the stage 1 change signal. Agents keep using `bd`.
- **Protocol.** JSON lines over a Unix socket: a versioned hello, one snapshot, then changes. The app shows the last snapshot while it reconnects.

### Shared states

Written once in `proto`. A build step writes `Generated.swift` and `generated_states.py`, and CI fails when they are out of date. `"Needs you"` becomes a state with a reason (question, permission, error, limit), so nothing reads the reason out of the text any more. The rows in the database keep their present words until their table moves.

## Steps

Each step gets its own plan, sub-workstreams, one review and an installation the owner approves.

| Step | Contents | Done when |
| --- | --- | --- |
| **1. Session host** | host, build, new terminals use it, old ones stay on dtach | targets for terminals met in the installed app; Claude, Codex, Antigravity, OpenCode and a shell each opened, quit, reopened; an app update with a program running |
| **2. Shared states and CI** | `proto`, generated Swift and Python, first workflow that runs the Python, Swift and Rust tests on pull requests, the core crates also on Linux | no state word is compared as a literal outside generated code |
| **3. Core: activity** | socket, reducer, store; hooks, terminals, snapshots; replaces `watch` and the 3-second loop's reading | two days in shadow, then the hook and sidebar targets met |
| **4. Core: outside actions** | stored effects; pull requests, comments, merges, sub-workstreams, Linear | killing the core at every point of each effect never does one twice |
| **5. The rest** | manager, reviews, Retro, bots, checkpoints, worktrees, settings; adapters finished; Python removed | the bundle has no `.py` file |

Steps 1 and 2 do not depend on each other and run at the same time, after stage 1 is installed.

On 2026-12-25 the owner asked to run steps 4 and 5 now, in parallel with step 3's shadow days. The parts that share no table with step 3 start at once; `2026-12-25-core-steps-4-5.md` in the plans has the split. Installations keep the order of the table.

**Shadow (step 3).** The core receives the same events as Python and computes the same rows, but nobody uses them. Differences are logged by row id and field name, without contents. Before that, the events recorded so far are replayed and compared. It takes over after two days without an unexplained difference; one starts the count again. Python stays available as the fallback throughout. (Two days instead of the first plan's seven, to finish sooner: a case that comes up once a week may show only after the change.)

On 2026-12-25 the owner ended the two days early: the core takes over that day, provided the comparison is clean when it does. All events recorded by then are replayed through the core's own code path first.

**Moving a group of tables.** All its writers move in one change. Python that still needs the data calls `meridian`. The schema number has one owner: `activity_schema.py` until step 3, the core after it. Going back to the previous app version must keep working for one release, so a step only adds tables and columns; the next release removes the old ones.

## Prototype

`scripts/probes/session-host`, throwaway. Results from 2026-12-24:

- **Same screen.** Output of vim, less, top, two shells, Claude Code and Codex was recorded, and nine variants were made from it (leaving the full screen, a full-screen program over a used shell). Each was cut at 40 points. In 640 of 640 comparisons a new view had the same text, styles, modes and cursor as the host. It was still the same after a change of width and after the rest of the output. Leaving out a part of the restore on purpose made the comparison fail. Both sides of this comparison are `libghostty-vt`.
- **In the app.** The present terminal view, unchanged, opened a program that had printed 60 lines and ignores resizes. Through dtach it stayed blank. Through the prototype it showed the text, Cyrillic and Chinese included. vim and the start screen of Claude Code also opened through the prototype. Only text was read back, not colours, and the view's Ghostty is another version than the host's.
- **Two mistakes it found.** The host must wait for the view's size before it sends the screen, because `DtachConnection` attaches first. And it must send wrapped lines whole: the view's first size is smaller than its final one, and lines cut at the first width stay cut.
- **Replacing the binary.** In each run a shell printed 40,000 lines while the host was replaced 16 to 20 times, in one run by a differently built binary. No line was lost, repeated or out of order, the connection stayed, and each replacement took 1 to 4 ms. The two builds used the same version of `libghostty-vt`.
- **Cost.** 1.8 MB of memory for an idle terminal and 2.6 MB after 160 KB of output; dtach needs 0.4 MB. With 165 terminals that is about 0.4 GB instead of 35 MB. The worst case is the 10 MB scrollback limit for each terminal. Building the screen took at most 12 ms on a busy Mac.

Not shown: Antigravity and OpenCode, a working agent in a long session, colours in the app's view, Linux and Intel Macs, many clients at once, and a replacement across versions of `libghostty-vt`.

**Tern.** `lib/term` is not needed: `libghostty-vt` has the parser Ghostty uses, and its output is what a Ghostty view reads. From Tern we take the socket peer check (`daemon/transport.rs`), the order of steps in an upgrade (`handoff.rs`) and, if needed, `responsibility.rs`, with its licence text.

## Risks

- **`libghostty-vt` is young.** Its Rust binding is used at a pinned commit, not a release, and its interface may change. Only one file of the host uses it. Its snapshot format carries no promise between versions, so a replacement also passes the screen as terminal output. The prototype did not try that path.
- **Zig is needed to build it.** `scripts/helpers.sh` fetches the pinned version and checks its sum, as it does for `bd` and dtach. The first build takes 3 to 4 minutes. People who install Meridian need neither Rust nor Zig.
- **Differences nobody wrote down.** The Python tests run against the core through the same commands wherever possible; the replayed events and the shadow days find others.
- **macOS privacy prompts.** Programs may ask under a different name when their parent changes. Step 1 checks folder, network and notification prompts before and after. A process that replaces its own binary keeps the identity it started with, and for that reason Tern starts a successor process on macOS instead. Which of the two the host uses was open until step 1 compared them.

  **Step 1 compared them** (`scripts/probes/session-host/replace-ways/run.sh`, 2026-12-24). The host uses `exec` in place:
  - With `exec`, the host keeps its pid and stays the parent of the program started before. A program started after is its child as well. Only the code signature of the host changes, to the new binary's.
  - With a successor, the program started before becomes a child of launchd (parent 1). Then the host can no longer wait for it, and the bridge no longer finds it below the host. That breaks closing, refreshing and the NO_COLOR check.
  - The responsible process, which folder prompts and Local Network settings name, could not be seen from an agent's shell: there every process is responsible for itself, under both ways. With `exec`, the parent of a program started before stays the same process, so what its prompts name should not change. That is unverified until the app copy of step 1 shows it (Task 7) and the owner sees a prompt after the installation (Task 8).
- **It stops halfway.** After each step the app is complete and simpler than before, so stopping is allowed.

## Old data

804 terminals are Offline, 1,000 are closed, and 2,818 subagent rows are kept for ever. In step 5, 90 days after a workstream is completed, its terminal, subagent and review rows and its review packets are deleted, after a backup. The owner agreed to this on 2026-12-24. Workstreams, tasks, checkpoints and worktrees are never deleted by it.

## Builder's calls

- Rust with one thread for state and a small pool for outside calls. SQLite through `rusqlite`, with the bundled library. No async framework unless step 4 shows a need.
- One host per terminal instead of one for all.
- JSON lines instead of a binary protocol: easy to read in a log, and the volume is small.
- 10 MB of scrollback, 10 s until compression, two days of shadow, one release of going back.
- Events are kept for 30 days for diagnosis. The state tables, not the events, are the record.
