#!/usr/bin/env python3
"""The bridge's `list` on a scratch home that holds a version 0 copy of the real activity.sqlite: first with the code
of 5da96ac, then with this tree, whose call does the upgrade, then with 5da96ac again.

Usage: scripts/probes/activity_schema_list.py SCRATCH [BEADS_BACKUP] [DATABASE]
SCRATCH must be a new or empty folder outside the live data folder and not above it.
BEADS_BACKUP defaults to the live data folder's backups/beads-before-flatten-2026-12-23/after, copied with
scratch_home.py, which clears the copy's backup remote before anything opens it. DATABASE defaults to the live
activity.sqlite, opened read-only and copied with SQLite's backup API. `gh` is a stub that fails and counts its calls,
and HTTP goes to a closed port, so neither GitHub nor Linear is reached. Prints exit codes, counts and versions only.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

REPOSITORY = Path(__file__).resolve().parents[2]
LIVE = Path.home() / "Library/Application Support/Meridian"
HELPERS = "/Applications/Meridian.app/Contents/Helpers"
OLD = "5da96ac"


def checkout(commit, scratch):
    folder = scratch / f"tree-{commit}"
    if not folder.exists():
        folder.mkdir()
        archive = subprocess.run(["git", "archive", commit, "Sources"], cwd=REPOSITORY, capture_output=True, check=True)
        subprocess.run(["tar", "-x", "-C", folder], input=archive.stdout, check=True)
    return folder / "Sources"


def state(path):
    with closing(sqlite3.connect(path, timeout=30)) as db:
        db.execute("PRAGMA query_only=ON")
        return (f"user_version={db.execute('PRAGMA user_version').fetchone()[0]} "
                f"journal_mode={db.execute('PRAGMA journal_mode').fetchone()[0]} "
                f"integrity={db.execute('PRAGMA integrity_check').fetchone()[0]} "
                f"activity rows={db.execute('SELECT count(*) FROM activity').fetchone()[0]}")


def main(scratch, beads=LIVE / "backups/beads-before-flatten-2026-12-23/after", database=LIVE / "activity.sqlite"):
    scratch, live = Path(scratch).resolve(), LIVE.resolve()
    if scratch == live or live in scratch.parents or scratch in live.parents:
        sys.exit("SCRATCH must be neither the live data folder, nor inside it, nor above it.")
    if scratch.exists() and any(scratch.iterdir()):
        sys.exit("SCRATCH must be a new or empty folder.")
    scratch.mkdir(parents=True, exist_ok=True)
    home, stub = scratch / "home", scratch / "bin"
    subprocess.run([sys.executable, REPOSITORY / "scripts/probes/scratch_home.py", beads, home], check=True,
                   stdout=subprocess.DEVNULL)
    with closing(sqlite3.connect(Path(database).absolute().as_uri() + "?mode=ro", uri=True, timeout=30)) as live, \
            closing(sqlite3.connect(home / "activity.sqlite")) as copy:
        live.backup(copy)
    os.chmod(home / "activity.sqlite", 0o600)
    stub.mkdir()
    calls = scratch / "gh-calls"
    (stub / "gh").write_text(f"#!/bin/sh\necho \"$1 $2\" >> '{calls}'\nexit 1\n")
    (stub / "gh").chmod(0o755)
    closed = "http://127.0.0.1:9"
    env = dict(os.environ, MERIDIAN_HOME=str(home), PATH=os.pathsep.join([str(stub), HELPERS, os.environ["PATH"]]),
               HTTPS_PROXY=closed, HTTP_PROXY=closed, https_proxy=closed, http_proxy=closed, ALL_PROXY=closed)
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPOSITORY, capture_output=True, text=True).stdout
    print(f"scratch home from {Path(beads).name}; database copied: {state(home / 'activity.sqlite')}")
    for label, sources in ((OLD, checkout(OLD, scratch)), (f"this tree at {head.strip()}", REPOSITORY / "Sources"),
                           (OLD, checkout(OLD, scratch))):
        started = time.monotonic()
        done = subprocess.run(["/usr/bin/python3", str(sources / "streams.py"), "list"], env=env, cwd=scratch,
                              capture_output=True, text=True, timeout=300)
        seconds = time.monotonic() - started
        try:
            rows = f"{len(json.loads(done.stdout))} workstreams"
        except ValueError:
            rows = f"no JSON; stderr ends {done.stderr.strip()[-200:]!r}"
        backups = sorted(p.name for p in (home / "backups").iterdir()) if (home / "backups").exists() else []
        print(f"list with {label:<22} exit={done.returncode} {seconds:5.1f} s, {rows}; then {state(home / 'activity.sqlite')}, "
              f"backups {backups}")
    print(f"gh calls: {len(calls.read_text().splitlines()) if calls.exists() else 0}")


if __name__ == "__main__":
    if not 2 <= len(sys.argv) <= 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
