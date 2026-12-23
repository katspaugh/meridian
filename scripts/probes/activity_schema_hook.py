#!/usr/bin/env python3
"""A real Claude hook command on a scratch home at version 0 while another process holds its activity.sqlite.

Usage: scripts/probes/activity_schema_hook.py [SCRATCH [DATABASE]]
SCRATCH is a path that does not exist yet, outside the live data folder; the probe makes it, and without one it makes
a folder with mkdtemp. The home in it is made by scratch_home.py from the live data folder's
backups/beads-before-flatten-2026-12-23/after, which clears the copy's backup remote before anything opens it.
DATABASE defaults to the live activity.sqlite, opened read-only and copied with SQLite's backup API; each case starts
from a fresh backup-API copy of that copy, at version 0 in rollback mode, with one terminal added.

Each case runs `streams.py hook` with a SessionStart event for that terminal while a second process holds the
database in a read transaction or in BEGIN IMMEDIATE for 4 s, and once more after it let go, with this tree and with
3f851cd, the parent of the change. It prints the exit code, the hook's time, the longest database() open inside it,
and the version and journal mode after. `gh` is a stub that fails, HTTP goes to a closed port, and HOME is the scratch
folder, so neither GitHub, Linear nor the owner's logs are reached. Prints no row contents.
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
BEFORE = "3f851cd"  # The parent of the change.
KEY, SID = "mx-probe-terminal", "probe-session"
HOLD = 4
HOLDER = r"""
import sqlite3, sys, time
db = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=30)
db.execute(sys.argv[2])
db.execute("SELECT count(*) FROM activity").fetchone()
print("held", flush=True)
time.sleep(float(sys.argv[3]))
db.execute("COMMIT")
"""
# Runs the hook as Claude does, through streams.main. How long each database() call took is written to the file in
# the first argument.
HOOK = r"""
import runpy, sys, time
times, sys.argv = sys.argv[1], sys.argv[2:]
sys.path.insert(0, sys.argv[0].rsplit("/", 1)[0])
import streams
open_database = streams.database
def timed():
    started = time.monotonic()
    db = open_database()
    with open(times, "a") as out:
        out.write(f"{time.monotonic() - started}\n")
    return db
streams.database = timed
streams.main(*sys.argv[1:])
"""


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


def state(path):
    with closing(sqlite3.connect(path, timeout=30)) as db:
        db.execute("PRAGMA query_only=ON")
        row = db.execute("SELECT state FROM activity WHERE id=?", (KEY,)).fetchone()
        return (f"user_version={db.execute('PRAGMA user_version').fetchone()[0]} "
                f"journal_mode={db.execute('PRAGMA journal_mode').fetchone()[0]} terminal state={row and row[0]}")


def main(scratch=None, database=LIVE / "activity.sqlite"):
    scratch = fresh(scratch)
    home, stub = scratch / "home", scratch / "bin"
    subprocess.run([sys.executable, REPOSITORY / "scripts/probes/scratch_home.py",
                    LIVE / "backups/beads-before-flatten-2026-12-23/after", home], check=True, stdout=subprocess.DEVNULL)
    master = scratch / "master.sqlite"
    with closing(sqlite3.connect(Path(database).absolute().as_uri() + "?mode=ro", uri=True, timeout=30)) as source, \
            closing(sqlite3.connect(master)) as copy:
        source.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")
        copy.execute("PRAGMA user_version=0")
        copy.execute("INSERT OR REPLACE INTO activity (id, session, state, detail) VALUES (?, ?, 'Working', '')",
                     (KEY, SID))
        copy.commit()
    stub.mkdir()
    (stub / "gh").write_text("#!/bin/sh\nexit 1\n")
    (stub / "gh").chmod(0o755)
    closed = "http://127.0.0.1:9"
    env = dict(os.environ, MERIDIAN_HOME=str(home), HOME=str(scratch), PATH=os.pathsep.join([str(stub), HELPERS,
               os.environ["PATH"]]), HTTPS_PROXY=closed, HTTP_PROXY=closed, https_proxy=closed, http_proxy=closed,
               ALL_PROXY=closed)
    for name in ("MERIDIAN_ISSUE", "MERIDIAN_TERMINAL", "BEADS_DIR"):
        env.pop(name, None)
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPOSITORY, capture_output=True, text=True).stdout
    tree = scratch / "tree"
    tree.mkdir()
    archive = subprocess.run(["git", "archive", BEFORE, "Sources"], cwd=REPOSITORY, capture_output=True, check=True)
    subprocess.run(["tar", "-x", "-C", tree], input=archive.stdout, check=True)
    path = home / "activity.sqlite"

    def hook(sources):
        times = scratch / "open-times"
        times.unlink(missing_ok=True)
        started = time.monotonic()
        done = subprocess.run(["/usr/bin/python3", "-c", HOOK, str(times), str(sources / "streams.py"), "hook", KEY, SID],
                              env=env, input=json.dumps({"hook_event_name": "SessionStart", "session_id": SID}),
                              capture_output=True, text=True, timeout=120)
        took = time.monotonic() - started
        opens = [float(line) for line in times.read_text().split()] if times.exists() else []
        tail = "" if done.returncode == 0 else f" stderr ends {done.stderr.strip()[-200:]!r}"
        return (f"hook exit={done.returncode} in {took:.2f} s, {len(opens)} database() calls, the longest "
                f"{max(opens, default=0):.2f} s{tail}")

    print(f"scratch home from scratch_home.py; copy of {Path(database).name}: {state(master)}")
    for label, begin in (("reading", "BEGIN"), ("in BEGIN IMMEDIATE", "BEGIN IMMEDIATE")):
        for code, sources in ((f"this tree at {head.strip()}", REPOSITORY / "Sources"), (BEFORE, tree / "Sources")):
            for suffix in ("", "-journal", "-wal", "-shm"):  # The previous case's copy, made by this run.
                Path(f"{path}{suffix}").unlink(missing_ok=True)
            with closing(sqlite3.connect(master)) as source, closing(sqlite3.connect(path)) as copy:
                source.backup(copy)
            holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(path), begin, str(HOLD)],
                                      stdout=subprocess.PIPE, text=True)
            holder.stdout.readline()
            print(f"version 0, another process {label} for {HOLD} s, hook from {code}:")
            print(f"  while it holds the file: {hook(sources)}; then {state(path)}")
            holder.wait()
            holder.stdout.close()
            print(f"  after it let go:         {hook(sources)}; then {state(path)}")
    logs = list((scratch / "Library/Logs/Meridian").glob("*.log"))
    lines = [line.split(" - ", 1)[-1] for log in logs for line in log.read_text().splitlines() if "activity" in line]
    print(f"activity lines the bridge logged: {lines or 'none'}")


if __name__ == "__main__":
    if len(sys.argv) > 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
