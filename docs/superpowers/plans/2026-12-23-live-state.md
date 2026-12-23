# Live State Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement your part task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Meridian refreshes from a cache and a snapshot process instead of re-reading Beads every 3 seconds, and the Beads store stays small.

**Architecture:** `beads.py` caches the full issue list on disk, keyed by the Dolt manifest. `beads_maintenance.py` flattens history when the store grows. A `watch` process then pushes snapshots to the app, and `activity_schema.py` gives `activity.sqlite` one versioned schema.

**Tech Stack:** Python 3 standard library, SwiftUI, `bd` 1.3.4, unittest, Swift Testing or XCTest as the existing tests use.

**Spec:** `docs/superpowers/specs/2026-12-23-live-state-design.md`

## Global Constraints

- Python must run on `/usr/bin/python3` with the standard library only.
- A new module is added to `build.sh` before its importers and to `exclude` in `Package.swift`. `streams.py` stays last.
- Never run `bd gc` or `bd prune`. Never open a copy of `.beads` before clearing `backups` in its `repo_state.json`.
- **The owner is working in the installed app, and so are you.** Do not replace or restart `/Applications/Meridian.app`, and do not write to `~/Library/Application Support/Meridian` except through your own workstream's `bd` and `link` commands. Test against a scratch home made with `scripts/probes/scratch_home.py` from `backups/beads-before-flatten-2026-12-23/after`. Installed-app behaviour is verified once, on the epic branch (Task 7); list it as unverified until then.
- Python tests: `scripts/test_parallel.py -j 4`. The Mac is busy, so never raise `-j` above 4. Baseline on 5da96ac: every module passes, apart from `test_worktree_setup`, `test_handoff` and `test_substreams`, which hit a 300 s limit that is now 1200 s and so have no baseline yet: run those on the starting commit before blaming a change. `test_usage_limits` failed once under load and passed alone.
- No visible UI change.

## Who does what

| Sub-workstream | Tasks | Owns | Starts |
| --- | --- | --- | --- |
| Cache Beads reads | 1, 2 | `beads.py`, `streams.py`, `manager.state`, the callers | now |
| Keep the Beads store small | 3 | `beads_maintenance.py`, `AttentionNotifications.swift` | now |
| Push live snapshots | 4, 5 | `watch` in `streams.py`, `SnapshotFeed.swift`, `Store`, `ManagerStore` | after 1–3 merge |
| Version the activity schema | 6 | `activity_schema.py`, `database()` | after 1–2 merge |

Both first sub-workstreams add one line to `build.sh` and `Package.swift`, and Task 3 adds one branch to `streams.main`. Whoever merges second resolves that.

## Review Focus

- A `bd` write that lands while the list is being read must appear in the next refresh. Task 1, `test_write_during_read_is_not_cached`.
- Blocked-task reminders must survive refreshing less often. Task 4, `test_blockers_stay_fresh_without_changes`.
- A workstream created while a refresh runs must not be marked Offline. Task 2, `test_terminal_started_during_refresh_stays_working`.
- An agent's `bd update` during a flatten must not be reported as lost data. Task 3, `test_issue_updated_after_first_clone_is_not_a_failure`.
- The app quitting or crashing must not leave `watch` behind. Task 4, `test_watch_exits_when_stdin_closes`.

---

### Task 1: Cache the issue list

**Files:** Create `Sources/beads.py`, `Tests/test_beads.py`. Modify `Sources/streams.py` (`bd`, `streams`), `Sources/substreams.py`, `Sources/linear_workstreams.py`, `Sources/workflow_data.py`, `Sources/workflow_scores.py`, `build.sh`, `Package.swift`.

**Produces:**
- `beads.signature(folder: Path) -> str | None`
- `beads.issues(bridge, fresh: bool = False) -> list[dict]` raises what `bridge.bd` raises
- `beads.GATE_BUSY = "workspace gate busy"`, `beads.MAX_AGE = 60`, `beads.GATE_WAIT = 20`

- [ ] Write tests against a real `bd` in a temporary home, skipped with a reason when no `bd` is found: `test_reads_keep_the_signature` (`list`, `show`, `ready`), `test_each_write_changes_the_signature` (create, update metadata, dep add, close, comment), `test_unchanged_store_starts_no_bd`, `test_flatten_invalidates`.
- [ ] Write tests with a fake `bridge.bd`: `test_write_during_read_is_not_cached`, `test_cache_older_than_60_seconds_is_reread`, `test_fresh_bypasses_the_cache`, `test_broken_cache_is_a_miss`, `test_unknown_layout_is_never_cached`, `test_cache_file_is_private` (0600), `test_empty_output_is_an_empty_list`.
- [ ] Write `test_gate_busy_is_retried` and `test_other_errors_are_not_retried` for `streams.bd`.
- [ ] Run them, see them fail, implement, see them pass.
- [ ] Replace all eight calls. `check_cap` and `linear-start` use `fresh=True`. `workflow_data` and `workflow_scores` keep treating errors and non-lists as no issues. `git grep '"--all", "--limit", "0"' Sources` must show only `beads.py`.
- [ ] Commit.

### Task 2: Refresh without holding the bridge lock

**Files:** Modify `Sources/streams.py` (`terminals`, `streams`, `main`), `Sources/manager.py` (`state`). Test: `Tests/test_workstream_terminals.py`, `Tests/test_manager.py`.

**Produces:** `streams.try_bridge_lock()`, a context manager that yields `True` when it got the lock without waiting, else `False`. Callers that already hold `bridge.lock` (`launch` and others) must still be able to call `terminals()`: opening the file again in the same process would find the lock busy, so check that they do not depend on the unlink, and pass the fact in if they do.

- [ ] Tests: `test_list_runs_while_the_lock_is_held` (another process holds `bridge.lock`; `list` returns within 5 s), `test_dead_socket_is_removed_only_under_the_lock`, `test_replaced_socket_is_not_removed` (a new daemon listens by the time the lock is taken), `test_launch_replaces_a_dead_socket`, `test_terminal_started_during_refresh_stays_working`, `test_vanished_worker_goes_offline`.
- [ ] Implement, run the full suite, commit.
- [ ] Measure on a scratch home: 20 runs of `list` before and after, printed as p50 and maximum. With an unchanged store p50 must be under 0.5 s and no `bd` process may start except after 60 s.

### Task 3: Keep the store small

**Files:** Create `Sources/beads_maintenance.py`, `Tests/test_beads_maintenance.py`. Modify `Sources/streams.py` (one branch in `main`), `Sources/AttentionNotifications.swift`, `build.sh`, `Package.swift`, `docs/workstreams.md` (one paragraph under local setup).

**Produces:** `beads_maintenance.run(bridge, now: float | None = None) -> dict` with `status` one of `small`, `waiting`, `busy`, `flattened`, `failed`, and `before`, `after` in bytes, `reason`. Bridge action `beads-maintain` prints it as JSON.

- [ ] Tests with a fake `bd` for the decisions: below 100 MB, 100 MB with and without a Working terminal, 250 MB with one, a second run in parallel (`busy`), too little disk space (`failed`, nothing changed), an existing failure marker (`failed`, nothing run), a failing flatten, a missing issue afterwards, `test_issue_updated_after_first_clone_is_not_a_failure`, `test_keeps_two_automatic_backups_and_every_other_folder`.
- [ ] One test with a real `bd`: a store with issues, a dependency, a label and a comment is unchanged after a run with the threshold lowered.
- [ ] `test_never_deletes_issues`: no command in the module contains `gc` or `prune`.
- [ ] `test_clone_never_points_at_the_live_backup`.
- [ ] Implement. `scripts/probes/beads_flatten.py` and `beads_compare.py` hold the sequence used by hand on 23 December, including how the gate lock behaves.
- [ ] Call it from the app after launch and every 30 minutes, never two at a time and never delaying the 3-second loop.
- [ ] Prove it on a scratch home built from the 1 GB `before` copy: size before and after, time the gate was held, and the comparison result.

### Task 4: `watch`

**Files:** Create `Sources/watch.py`, `Tests/test_watch.py`. Modify `Sources/streams.py`, `Sources/manager.py`, `build.sh`, `Package.swift`.

**Consumes:** `beads.signature`, `beads.issues`, `streams.try_bridge_lock`.

**Produces:** action `watch` with the line protocol in the spec; `manager.state(bridge, rows=None)`; setting `blockers_seen` read by `agent_context` in place of `current_blockers.seen`.

- [ ] Tests: `test_second_refresh_writes_nothing` (`data_version` unchanged after two `streams()` calls on unchanged data), `test_snapshot_only_when_changed`, `test_hook_write_appears_within_one_second`, `test_beads_write_appears`, `test_alive_line_when_idle`, `test_error_line_then_recovery`, `test_watch_exits_when_stdin_closes`, `test_blockers_stay_fresh_without_changes`, `test_lines_are_whole_json` (a title with newlines and U+2028).
- [ ] Implement, run the full suite, commit.
- [ ] Measure CPU over 60 idle seconds on a scratch home: under 2% of one core.

### Task 5: `SnapshotFeed` in the app

**Files:** Create `Sources/SnapshotFeed.swift`, `Tests/MeridianTests/SnapshotFeedTests.swift`. Modify `Sources/Meridian.swift` (`Store`), `Sources/ManagerStore.swift`, `Sources/AttentionNotifications.swift`.

- [ ] Tests with a fake process: snapshots reach both stores; a line split across reads; an unknown `version` or `type` is ignored; restart delays 1, 2, 4… 30 s and reset after a snapshot; 30 s of silence restarts; the fallback refresh runs while down and stops after; a snapshot built before a just-created stream does not remove its row.
- [ ] Implement. The process gets the same environment as `Bridge.environment`, starts only after setup passed, and is ended with the app.
- [ ] `swift build` and `swift test`, commit.

### Task 6: Versioned schema and WAL

**Files:** Create `Sources/activity_schema.py`, `Tests/test_activity_schema.py`. Modify `Sources/streams.py` (`database`) and the modules whose `initialize` adds columns.

**Produces:** `activity_schema.LATEST: int`, `activity_schema.migrate(db, path: Path) -> None`.

- [ ] Tests: a new database, a copy of a version 0 database with rows in every table, a half-finished migration (rolls back, runs again), two processes migrating at once, a newer `user_version` left alone, a backup saved once, a reader that finishes while a writer holds its transaction.
- [ ] Implement, run the full suite, commit.

### Task 7: Install and verify (parent workstream)

- [ ] Build the epic branch, compare the bundle with the build output, and agree the moment to restart with the owner.
- [ ] Run `scripts/probes/refresh_times.py` over an hour. Expect `bd list` only after changes or 60 s, and `list` missing from the lock table.
- [ ] In the installed app: create a workstream, see a state change within 1 s, kill `watch` and see it return, quit and find no process left, and check a blocked-task reminder still arrives after 2 idle minutes.
