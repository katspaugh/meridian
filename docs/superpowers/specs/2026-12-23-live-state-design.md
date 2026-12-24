# Live state instead of polling: design

Date: 2026-12-23. Status: approved direction; the owner asked for the spec, the plan and the implementation together.

## Why

Meridian feels slow, and most of that is not Python. Every 3 seconds the app starts new processes that read the whole Beads database under one global lock, twice: once for `list` and again inside `manager-state`.

Measured from the installed app's own log on the owner's Mac, which usually runs many agents at once:

| Seconds | p50 | p95 | max |
| --- | --- | --- | --- |
| `bd list --all` during a refresh, before the history was flattened | 2.99 | 15.77 | 46.17 |
| The same, in the first 12 minutes after | 0.90 | 4.59 | 11.80 |
| `list` holding `bridge.lock`, before | 3.33 | 16.54 | 47.06 |
| `list` holding `bridge.lock`, after | 1.49 | 5.67 | 12.97 |
| Reading `activity.sqlite` and building the rows | 0.2–0.45 | 1.2–1.6 | 3.85 |

`scripts/probes/refresh_times.py` prints these. Across five days, `list` held the lock for about 15 hours in total. On 22 December one command waited 530 s for it.

Two causes:

1. **Dolt history.** Each `bd` write is a commit. 12,465 commits in six weeks grew the store to 1 GB. On 23 December it was flattened to 10.5 MB with all 30 tables unchanged. At about 24 MB a day it will grow back.
2. **Re-reading data that did not change.** Beads changes a few times a minute at most. Meridian reads all 3,900 issues (4.4 MB) dozens of times a minute.

## What the owner decided

- Keep Beads. (`bd` 1.3.4 has no SQLite backend, so it stays on Dolt.)
- Replace polling with a cache and events, and keep the store small.
- Borrow from Stencil's Tern (MIT) where it helps.
- Write the spec and plan, split them into sub-workstreams and implement.

## Goals

1. A refresh with no change in Beads starts no `bd` process.
2. Refreshing the sidebar never makes another command wait on `bridge.lock`.
3. The Beads store stays under about 100 MB without anyone looking after it, and no task, comment or dependency is ever lost.
4. An agent's change of state shows in the sidebar within 1 second, not 3 seconds plus a refresh.
5. `activity.sqlite` has one versioned schema, and readers do not block writers.

## Non-goals

- Replacing Beads, or changing the `bd` commands agents run.
- Rewriting the Python bridge in Rust now. See "Later phases".
- Any visible change to the app, apart from it being faster.
- Shrinking `.beads/backup` (Dolt's own backup, 553 MB). Report its size; do not touch it.

## Anti-goals

- **Stale state shown as current.** A cache that misses a write is worse than a slow refresh.
- **Losing the side effects of a refresh.** `streams()` also marks vanished workers Offline, records blockers, renews `current_blockers.seen` (hooks ignore rows older than 60 s) and backfills links. The 3-second app loop also drives bots, pull request polling, sub-workstream delivery and notifications.
- **Weaker gates.** The read-only question gate and the Linear key gate must not depend on any new process.
- **Maintenance that deletes issues.** `bd gc` and `bd prune` delete closed issues after 90 days. Completed workstreams are closed issues. Never run either.

## Approaches considered

1. **Cache on disk first, then one long-lived snapshot process (chosen).** The cache helps every caller at once, including the present loop, and can ship alone. The snapshot process then removes the loop's remaining cost. Python stays, so existing tests keep their value.
2. **A Rust daemon that owns everything, now.** The best end state, but nothing improves until most of 13,000 lines are ported, and the slow part was never the language.
3. **Dolt in server mode.** About as fast as a flattened store in our test. It adds a server to supervise and leaves the 4.4 MB re-read in place.

## Phase 1: cached Beads reads

New module `Sources/beads.py`.

**Change signal.** Every `bd` write (create, update, dep, close) rewrote `embeddeddolt/<db>/.dolt/noms/manifest` with a new root hash and grew the journal beside it. Reads (`list`, `show`, `ready`) change neither the content nor the size, but once a journal exists they rewrite both files, so modification times are not a signal. `last-touched` changes on reads too. The signature is the manifest's bytes plus the name and size of each file directly in `noms/`, without the temporary `nbs_manifest_*` files that every command creates.

This is an undocumented detail of Dolt, so:

- An unknown layout (no manifest, more than one database, `dolt_mode` other than `embedded`) means no signature, and every read goes to `bd`.
- A cached answer is never older than 60 s, even when the signature matches.
- The signature is taken before and after the read. If they differ, the answer is returned but not saved.

**Storage.** Each bridge call is its own process, so the cache is a file: `ROOT/cache/issues.json`, mode 0600, replaced atomically. An unreadable cache is a miss, never an error.

**Callers.** All eight `bd list --all --limit 0 --json` calls use `beads.issues(bridge)`. Two decide something that must not rest on a stale answer: `substreams.check_cap` and Linear's match before creating a stream. They pass `fresh=True`.

**Lock.** `list` and `manager-state` stop taking `bridge.lock` around the whole refresh. Only two writes need it, because they conclude that something is gone: removing a dead terminal socket and marking a worker Offline. Each takes the lock without waiting, checks again inside it, and is skipped until the next refresh when the lock is busy.

**Maintenance in progress.** While Phase 2 runs, `bd` refuses other commands with "workspace gate busy". `bd()` retries that one error for up to 20 s. Agents that call `bd` directly see its message, "retry when it completes".

## Phase 2: Beads maintenance

New module `Sources/beads_maintenance.py` and bridge action `beads-maintain`, called by the app every 30 minutes and once after launch.

- It does nothing below 100 MB of `embeddeddolt`. From 100 MB it runs when no terminal is Working. From 250 MB it runs regardless, because with many agents that moment may never come.
- It uses `bd flatten --force`. `bd compact --days 7` was tried on a clone of the store: it replays each recent commit and did not finish in 90 s, with the store locked. Flatten took 3 to 7 s. Meridian does not use Dolt history.
- Order: clone `embeddeddolt` (copy-on-write) to `ROOT/backups/beads-auto-<UTC time>/` while holding Beads' own gate lock, flatten, clone again, then compare. The comparison is `bd export` of each clone, issues with their dependencies, labels and comments, plus the count of each.
- If issues are missing or differ, other than ones updated after the first clone, it keeps the backup, writes a failure marker with the reason and stops running until the marker is removed. The app shows the reason as a load error. It does not restore by itself: agents may have written since.
- It keeps the newest two `beads-auto-*` folders. It never touches any other folder in `backups`.
- One run at a time (`fcntl` lock without waiting), and a disk-space check of three times the store first.

The comparison opens clones, whose Dolt backup setting still points at the live `.beads/backup`. It must be cleared in the clone before `bd` opens it, as `scripts/probes/scratch_home.py` does.

## Phase 3: one snapshot process

New bridge action `watch`, a long-lived child of the app.

- Twice a second it checks cheap signals: the Beads signature, SQLite's `PRAGMA data_version`, the names in the terminal socket folder. When one changed, or 10 s passed (30 s while no terminal works), it builds the rows once and derives the manager state from the same rows.
- It writes one JSON object per line to stdout: `{"type":"snapshot","version":1,"order":[…],"streams":[…],"manager":{…}}` when the content changed. `order` has the ID of every row and `streams` only the rows that changed, because all rows together are more than 10 MB, and `{"type":"alive"}` at least every 10 s. Errors are `{"type":"error","message":…}`, and it keeps going.
- It exits when stdin closes, so it never outlives the app, including after a crash or an update.
- `streams()` must write only real differences. Otherwise each refresh changes `data_version` and triggers the next one. The 60-second freshness of blocker reminders moves to one timestamp that `watch` renews every 20 s.
- In the app, `SnapshotFeed` owns the process, applies snapshots to `Store` and `ManagerStore`, and restarts it after an exit or 30 s of silence, with 1, 2, 4… up to 30 s between attempts. While it is down the app refreshes with `list` and `manager-state` as today.
- An action in the app (create, open, close) still refreshes at once.
- The 3-second loop stays for notifications, bots, pipelines and sub-workstreams. It reads the latest snapshot instead of starting `list` and `manager-state`.

`watch` owns no state and answers no gate. Killing it at any moment loses nothing.

## Phase 4: one schema for activity.sqlite

New module `Sources/activity_schema.py`.

- `PRAGMA user_version` names the schema. Version 1 is what the `initialize` functions create today, including their ad hoc added columns. Each later change is one numbered migration, run in one `BEGIN IMMEDIATE` transaction.
- `database()` runs migrations only when the version is behind. A version from a newer Meridian is left alone, so going back to an older app keeps working.
- WAL mode, `synchronous=NORMAL`, and the present 10 s timeout. A copy of the database is saved in `backups` before the first change.

Creating the tables on every open costs almost nothing today (under 10 ms). This phase is for correctness and for readers not blocking writers, not speed.

## Later phases (not in this plan)

- **Shared states.** `"Needs you"`, `"Working"` and the others steer logic in 12 Python and 11 Swift files. Generate both sides from one definition.
- **Session host in Rust**, replacing `dtach`: it keeps the screen, so a terminal attaches with its content instead of the resize trick and a cache of 24 live surfaces. Tern has the parts to study or copy under MIT: PTY and screen model (`lib/term`), upgrade without ending programs (`daemon/server/handoff.rs`, `successor.rs`, `rescue.rs`), socket peer checks (`daemon/transport.rs`), macOS responsibility for privacy prompts (`lib/os/src/responsibility.rs`), and the OSC 7501 and 7577 protocols. Open question for a spike: `lib/term` brings 19 internal crates and nightly Rust, and its snapshots are its own format, which Ghostty cannot read; `libghostty-vt` is the alternative. Rust is not installed on the owner's Mac, so the spike waits for the owner.
- **Linux and Windows clients**, after the session host.

## Builder's calls

- 60 s cache limit, 100 and 250 MB thresholds, two backups kept, 0.5 s signal check, 10 s full rebuild.
- Python for `watch`, so the row-building code is not written twice.
