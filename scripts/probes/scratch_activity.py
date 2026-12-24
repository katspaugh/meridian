#!/usr/bin/env python3
"""Put a copy of the live activity database in a scratch home, for probes that need real workstream activity.

Usage: scratch_activity.py SCRATCH_HOME [--without-pipelines]
SCRATCH_HOME comes from scratch_home.py. The live database is opened read-only and copied with SQLite's backup API,
which reads a consistent snapshot while agents keep writing. Never start an app on the result: its rows point at real
worktrees, transcripts and pull requests. Probes that only run `streams.py watch` or `list` read those files and
write only to the copy.

A pipeline that is running shows times projected from the clock, so every build of its row differs: an app with one
is never idle. --without-pipelines removes the runs from the copy, as when none is running.
"""
from pathlib import Path
import sqlite3
import sys


def main(home, without_pipelines=False):
    home = Path(home).resolve()
    live = Path.home() / "Library/Application Support/Meridian/activity.sqlite"
    if not (home / ".beads").is_dir() or home == live.parent.resolve():
        sys.exit("Give a scratch home made by scratch_home.py.")
    source = sqlite3.connect(f"file:{live}?mode=ro", uri=True)
    target = sqlite3.connect(home / "activity.sqlite")
    source.backup(target)
    rows = target.execute("SELECT count(*) FROM activity").fetchone()[0]
    if without_pipelines:
        runs = target.execute("DELETE FROM pipeline_runs").rowcount
        target.commit()
        print(f"removed {runs} pipeline runs from the copy")
    source.close()
    target.close()
    print(f"{home / 'activity.sqlite'}: {rows} activity rows")


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3) or sys.argv[2:] not in ([], ["--without-pipelines"]):
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2:] == ["--without-pipelines"])
