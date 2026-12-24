#!/usr/bin/env python3
"""What WAL mode does to activity.sqlite's -wal and -shm files, on a new database in a temporary folder.

Usage: scripts/probes/activity_wal_files.py
Shows when the two files exist, that a read-only open fails while neither exists, that a killed process leaves them
for the next open to recover, and that a copy of the main file alone then misses committed rows while a backup
through SQLite does not.
"""
from contextlib import closing
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile

SOURCES = Path(__file__).resolve().parents[2] / "Sources"
PYTHON = "/usr/bin/python3"


def bridge(home, code):
    """Run code in a child that opened the database through this tree's database(), as a bridge call does."""
    script = f"import os, signal, sys; sys.path.insert(0, {str(SOURCES)!r}); import streams; db = streams.database()\n{code}"
    return subprocess.run([PYTHON, "-c", script], env=dict(os.environ, MERIDIAN_HOME=str(home)), capture_output=True,
                          text=True)


def files(home):
    return " ".join(f"{p.name}({p.stat().st_size})" for p in sorted(home.glob("activity.sqlite*")))


def rows(path):
    try:
        with closing(sqlite3.connect(path)) as db:
            return db.execute("SELECT count(*) FROM activity").fetchone()[0]
    except sqlite3.Error as error:
        return f"error: {error}"


def read_only(path):
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            return f"{db.execute('SELECT count(*) FROM activity').fetchone()[0]} rows"
    except sqlite3.Error as error:
        return f"error: {error}"


def cli_read_only(path):
    done = subprocess.run(["sqlite3", "-readonly", str(path), "SELECT count(*) FROM activity"], capture_output=True,
                          text=True)
    return f"exit={done.returncode} {(done.stdout or done.stderr).strip()}"


def main():
    with tempfile.TemporaryDirectory() as scratch:
        home = Path(scratch)
        path = home / "activity.sqlite"
        print(f"SQLite {sqlite3.sqlite_version} from {PYTHON}")
        bridge(home, "db.close()")
        print(f"a bridge call made it and closed at once:    {files(home)}")
        print(f"  read-only open now:                          {read_only(path)}")
        print(f"  sqlite3 -readonly now:                       {cli_read_only(path)}")
        bridge(home, "db.execute('SELECT count(*) FROM activity').fetchone(); db.close()")
        print(f"after a bridge call that read and closed:    {files(home)}")
        print(f"  read-only open now:                          {read_only(path)}")
        print(f"  sqlite3 -readonly now:                       {cli_read_only(path)}")
        with closing(sqlite3.connect(path)) as other:
            other.execute("SELECT 1").fetchone()
            print(f"while another connection is open:            {files(home)}")
            print(f"  read-only open now:                          {read_only(path)}")
            print(f"  sqlite3 -readonly now:                       {cli_read_only(path)}")
        killed = bridge(home, "db.execute(\"INSERT INTO activity (id) VALUES ('t')\"); db.commit()\n"
                              "os.kill(os.getpid(), signal.SIGKILL)")
        print(f"a process committed a row, then got SIGKILL: {files(home)} (exit {killed.returncode})")
        plain = home / "plain-copy.sqlite"
        shutil.copyfile(path, plain)
        print(f"  copy of activity.sqlite alone sees:          {rows(plain)} rows")
        with closing(sqlite3.connect(path)) as source, closing(sqlite3.connect(home / "backup-copy.sqlite")) as target:
            source.backup(target)
        print(f"  copy through SQLite's backup sees:           {rows(home / 'backup-copy.sqlite')} rows")
        recovered = bridge(home, "print(db.execute('SELECT count(*) FROM activity').fetchone()[0]); db.close()")
        print(f"next bridge call sees {recovered.stdout.strip()} row(s); afterwards:   {files(home)}")
        # As in a copy made without them, or with an SQLite that deletes them on the last close. The -wal is empty.
        for suffix in ("-wal", "-shm"):
            path.with_name(path.name + suffix).unlink()
        print(f"with both removed after a clean close:       {files(home)}")
        print(f"  read-only open now:                          {read_only(path)}")
        print(f"  sqlite3 -readonly now:                       {cli_read_only(path)}")
        print(f"  a read-write open now sees:                  {rows(path)} rows; afterwards: {files(home)}")


if __name__ == "__main__":
    main()
