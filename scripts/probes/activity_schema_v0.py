#!/usr/bin/env python3
"""Print the schema an earlier commit's database() created, before activity.sqlite had a version number.

Usage: scripts/probes/activity_schema_v0.py [COMMIT] > Tests/activity_schema_v0.sql   (default 3f851cd)
The commit's Sources run in a temporary MERIDIAN_HOME, so no real data is opened. Tests build version 0 databases
from the output and check that version 1 has exactly these tables and columns.
"""
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
import tempfile

REPOSITORY = Path(__file__).resolve().parents[2]


def main(commit="3f851cd"):
    with tempfile.TemporaryDirectory() as scratch:
        sources, home = Path(scratch) / "tree", Path(scratch) / "home"
        sources.mkdir()
        home.mkdir()
        archive = subprocess.run(["git", "archive", commit, "Sources"], cwd=REPOSITORY, capture_output=True, check=True)
        subprocess.run(["tar", "-x", "-C", sources], input=archive.stdout, check=True)
        subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import streams; streams.database().close()",
                        str(sources / "Sources")], env=dict(os.environ, MERIDIAN_HOME=str(home), HOME=str(home)), check=True)
        with sqlite3.connect(home / "activity.sqlite") as db:
            rows = db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' "
                              "ORDER BY rowid").fetchall()
    revision = subprocess.run(["git", "rev-parse", "--short", commit], cwd=REPOSITORY, capture_output=True, text=True,
                              check=True).stdout.strip()
    print(f"-- activity.sqlite as database() created it at {revision}, before PRAGMA user_version was used.")
    print("-- Made by scripts/probes/activity_schema_v0.py. Version 1 of Sources/activity_schema.py is exactly this.")
    for sql, in rows:
        print(sql + ";")


if __name__ == "__main__":
    main(*sys.argv[1:])
