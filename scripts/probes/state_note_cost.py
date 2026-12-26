#!/usr/bin/env python3
"""What a hook pays for the note of when Python writes a terminal's state (`activity_writes._note_states`).
    scripts/probes/state_note_cost.py [ROUNDS]
Runs `streams.hook` in this process ROUNDS (300) times for each event with the note, and as often without it, in random order,
in a temporary data folder that Python owns after a core did. Each hook opens connections of its own, as a real one does.
Another one stays open meanwhile, as the app's do: SQLite would else empty its log to the disk after each hook. The start of a
hook's process is not counted. Prints the median and the 95th percentile, in milliseconds, and how many rows the notes made."""
import contextlib
import io
import json
import os
from pathlib import Path
import random
import statistics
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Sources"))
import activity_writes
import streams

EVENTS = {
    "a tool's result, which writes the state": dict(hook_event_name="PostToolUse", tool_name="Read", tool_input={}, tool_response=""),
    "a permission's notification, which does too": dict(hook_event_name="Notification", message="May I?",
                                                        notification_type="permission_prompt"),
    "a tool's start, which writes only the tool": dict(hook_event_name="PreToolUse", tool_name="Read", tool_input={"file_path": "a"}),
}


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 300
    with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, MERIDIAN_HOME=folder), \
            patch.object(streams, "ROOT", Path(folder)):
        with contextlib.closing(streams.database()) as db, db:
            db.execute("INSERT INTO workstream_terminals VALUES ('t','t','claude','Claude')")
            db.execute("INSERT INTO activity VALUES ('t','s','Working','Busy.',NULL)")
            db.execute("CREATE TABLE core_turns (terminal TEXT PRIMARY KEY, began REAL NOT NULL, shown REAL NOT NULL) WITHOUT ROWID")
        note, took = activity_writes._note_states, {(name, noted): [] for name in EVENTS for noted in (False, True)}
        runs = [run for run in took for _ in range(rounds)]
        random.shuffle(runs)
        with contextlib.closing(streams.database()) as db:
            db.execute("SELECT count(*) FROM activity").fetchone()
            for name, noted in runs:
                with patch.object(activity_writes, "_note_states", note if noted else lambda db: None), \
                        patch.object(sys, "stdin", io.StringIO(json.dumps(dict(EVENTS[name], session_id="s")))), \
                        contextlib.redirect_stdout(io.StringIO()):
                    started = time.perf_counter()
                    streams.hook("t", "s")
                    took[name, noted].append((time.perf_counter() - started) * 1000)
            for name in EVENTS:
                (old, old95), (new, new95) = ((statistics.median(times), sorted(times)[int(rounds * 0.95)])
                                              for times in (took[name, False], took[name, True]))
                print(f"{name}: median {old:.2f} without, {new:.2f} with, {new - old:+.2f}; 95% {old95:.2f} and {new95:.2f}")
            print("rows in core_turns:", db.execute("SELECT count(*) FROM core_turns").fetchone()[0])


if __name__ == "__main__":
    main()
