#!/usr/bin/env python3
"""The bridge's `list` on a scratch home that holds a version 0 copy of the real activity.sqlite: first with the code
of 5da96ac, then with this tree, whose call does the upgrade, then with 5da96ac again.

Usage: scripts/probes/activity_schema_list.py [SCRATCH [BEADS_BACKUP [DATABASE]]]
SCRATCH is a path that does not exist yet, outside the live data folder: the probe makes it, or one with mkdtemp
when none is given.
BEADS_BACKUP defaults to the live data folder's backups/beads-before-flatten-2026-12-23/after, copied with
scratch_home.py, which clears the copy's backup remote before anything opens it. DATABASE defaults to the live
activity.sqlite, opened read-only and copied with SQLite's backup API. `gh` is a stub that fails and counts its calls,
HTTP goes to a closed port and HOME is the scratch folder, so neither GitHub, Linear nor the owner's logs are
reached. Prints exit codes, counts and versions only.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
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


def fresh(scratch):
    """The probe's folder, made now: a path that exists is refused, so the probe deletes only what it made in this run.
    Without a path it makes one with mkdtemp."""
    if scratch is None:
        return Path(tempfile.mkdtemp(prefix="activity-probe-"))
    scratch, live = Path(scratch).absolute(), LIVE.resolve()
    if live in scratch.resolve().parents:
        sys.exit("SCRATCH must be outside the live data folder.")
    try:
        scratch.mkdir(mode=0o700)  # Its parent must exist; an existing path fails here.
    except FileExistsError:
        sys.exit("SCRATCH exists. Give a path that does not, and the probe makes it.")
    return scratch.resolve()


def main(scratch=None, beads=LIVE / "backups/beads-before-flatten-2026-12-23/after", database=LIVE / "activity.sqlite"):
    scratch = fresh(scratch)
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
    env = dict(os.environ, MERIDIAN_HOME=str(home), HOME=str(scratch),
               PATH=os.pathsep.join([str(stub), HELPERS, os.environ["PATH"]]),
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
    if len(sys.argv) > 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
