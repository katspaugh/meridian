#!/usr/bin/env python3
"""A real Claude hook command while another process holds a copy of activity.sqlite, before and after WAL.

Usage: scripts/probes/activity_schema_hook.py SCRATCH [DATABASE]
SCRATCH must be a new or empty folder outside the live data folder and not above it. DATABASE defaults to the live
activity.sqlite, opened read-only and copied with SQLite's backup API. Each case runs `streams.py hook` with a
SessionStart event for a terminal added to the copy, while a second process holds the copy in a read transaction or
in BEGIN IMMEDIATE for a few seconds, with this tree and with the code before the change. `gh` is a stub that fails and HTTP goes to a closed port. Prints exit codes,
times, versions and journal modes only.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time

REPOSITORY = Path(__file__).resolve().parents[2]
LIVE = Path.home() / "Library/Application Support/Meridian"
HELPERS = "/Applications/Meridian.app/Contents/Helpers"
BEFORE = "3f851cd"  # The parent of the change.
KEY, SID = "mx-probe-terminal", "probe-session"
HOLDER = r"""
import sqlite3, sys, time
db = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=30)
db.execute(sys.argv[2])
db.execute("SELECT count(*) FROM activity").fetchone()
print("held", flush=True)
time.sleep(float(sys.argv[3]))
db.execute("COMMIT")
"""


def state(path):
    with closing(sqlite3.connect(path, timeout=30)) as db:
        db.execute("PRAGMA query_only=ON")
        row = db.execute("SELECT state FROM activity WHERE id=?", (KEY,)).fetchone()
        return (f"user_version={db.execute('PRAGMA user_version').fetchone()[0]} "
                f"journal_mode={db.execute('PRAGMA journal_mode').fetchone()[0]} terminal state={row and row[0]}")


def main(scratch, database=LIVE / "activity.sqlite"):
    scratch, live = Path(scratch).resolve(), LIVE.resolve()
    if scratch == live or live in scratch.parents or scratch in live.parents:
        sys.exit("SCRATCH must be neither the live data folder, nor inside it, nor above it.")
    if scratch.exists() and any(scratch.iterdir()):
        sys.exit("SCRATCH must be a new or empty folder.")
    scratch.mkdir(parents=True, exist_ok=True)
    master = scratch / "master.sqlite"
    with closing(sqlite3.connect(Path(database).absolute().as_uri() + "?mode=ro", uri=True, timeout=30)) as source, \
            closing(sqlite3.connect(master)) as copy:
        source.backup(copy)
        copy.execute("PRAGMA journal_mode=DELETE")
        copy.execute("INSERT OR REPLACE INTO activity (id, session, state, detail) VALUES (?, ?, 'Working', '')",
                     (KEY, SID))
        copy.commit()
    stub = scratch / "bin"
    stub.mkdir()
    (stub / "gh").write_text("#!/bin/sh\nexit 1\n")
    (stub / "gh").chmod(0o755)
    closed = "http://127.0.0.1:9"
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPOSITORY, capture_output=True, text=True).stdout

    tree = scratch / "tree"
    tree.mkdir()
    archive = subprocess.run(["git", "archive", BEFORE, "Sources"], cwd=REPOSITORY, capture_output=True, check=True)
    subprocess.run(["tar", "-x", "-C", tree], input=archive.stdout, check=True)

    def hook(home, sources):
        env = dict(os.environ, MERIDIAN_HOME=str(home), PATH=os.pathsep.join([str(stub), HELPERS, os.environ["PATH"]]),
                   HTTPS_PROXY=closed, HTTP_PROXY=closed, https_proxy=closed, http_proxy=closed, ALL_PROXY=closed)
        started = time.monotonic()
        done = subprocess.run(["/usr/bin/python3", str(sources / "streams.py"), "hook", KEY, SID], env=env,
                              input=json.dumps({"hook_event_name": "SessionStart", "session_id": SID}),
                              capture_output=True, text=True, timeout=120)
        tail = "" if done.returncode == 0 else f" stderr ends {done.stderr.strip()[-200:]!r}"
        return f"hook exit={done.returncode} in {time.monotonic() - started:.2f} s{tail}"

    print(f"copy of {Path(database).name}: {state(master)}")
    cases = (("version 1 in rollback mode, another process reading for 4 s", 1, "BEGIN", 4),
             ("version 1 in rollback mode, another process in BEGIN IMMEDIATE for 4 s", 1, "BEGIN IMMEDIATE", 4),
             ("version 0, another process reading for 2 s", 0, "BEGIN", 2))
    for (label, version, begin, seconds), (code, sources) in [
            (case, code) for case in cases
            for code in ((f"this tree at {head.strip()}", REPOSITORY / "Sources"), (BEFORE, tree / "Sources"))]:
        home = scratch / f"case-{len(list(scratch.iterdir()))}"
        home.mkdir()
        path = home / "activity.sqlite"
        shutil.copyfile(master, path)  # A file of the scratch copy, closed and in rollback mode: no -wal to miss.
        with closing(sqlite3.connect(path)) as db:
            db.execute(f"PRAGMA user_version={version}")
            db.execute("UPDATE activity SET state='Working' WHERE id=?", (KEY,))
            db.commit()
        holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(path), begin, str(seconds)], stdout=subprocess.PIPE,
                                  text=True)
        holder.stdout.readline()
        print(f"{label}, hook from {code}:")
        print(f"  while it holds the file: {hook(home, sources)}; then {state(path)}")
        holder.wait()
        holder.stdout.close()
        print(f"  after it let go:         {hook(home, sources)}; then {state(path)}")


if __name__ == "__main__":
    if not 2 <= len(sys.argv) <= 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
