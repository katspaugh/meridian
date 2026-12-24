#!/usr/bin/env python3
"""Where a fresh process's open of activity.sqlite spends its time, in rollback mode and in WAL, with no other
connection open and with one.

Usage: scripts/probes/activity_open_cost.py
Works in a folder made with mkdtemp, on two new databases with the schema of Tests/activity_schema_v0.sql and no rows,
one left in rollback mode and one switched to WAL. Each run is a new /usr/bin/python3 process that times
sqlite3.connect, the first statement (PRAGMA user_version), one SELECT and close, plain sqlite3 without the bridge.
Runs alternate between the two modes. Prints medians and 90th percentiles in ms and the load average.
"""
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import statistics
import subprocess
import tempfile

REPOSITORY = Path(__file__).resolve().parents[2]
RUNS = 40
CHILD = r"""
import sqlite3, sys, time
t0 = time.perf_counter()
db = sqlite3.connect(sys.argv[1], timeout=10)
t1 = time.perf_counter()
db.execute("PRAGMA user_version").fetchone()
t2 = time.perf_counter()
db.execute("SELECT count(*) FROM activity").fetchone()
t3 = time.perf_counter()
db.close()
t4 = time.perf_counter()
print(" ".join(f"{(b - a) * 1000:.4f}" for a, b in ((t0, t1), (t1, t2), (t2, t3), (t3, t4), (t0, t4))))
"""
PARTS = ("connect", "first statement", "SELECT", "close", "total")


def load():
    return "load average " + " ".join(f"{x:.1f}" for x in os.getloadavg())


def main():
    folder = Path(tempfile.mkdtemp(prefix="activity-open-cost-"))
    paths = {}
    for mode in ("delete", "wal"):
        paths[mode] = folder / f"{mode}.sqlite"
        with closing(sqlite3.connect(paths[mode])) as db:
            db.executescript((REPOSITORY / "Tests/activity_schema_v0.sql").read_text())
            db.execute(f"PRAGMA journal_mode={mode}")
            db.execute("PRAGMA user_version").fetchone()
    print(f"{RUNS} fresh processes per mode and case, alternating; {load()}")
    for other_open in (False, True):
        holders = [sqlite3.connect(path) for path in paths.values()] if other_open else []
        for holder in holders:
            holder.execute("SELECT count(*) FROM activity").fetchone()
        times = {mode: [] for mode in paths}
        for _ in range(RUNS):
            for mode, path in paths.items():
                done = subprocess.run(["/usr/bin/python3", "-c", CHILD, str(path)], capture_output=True, text=True,
                                      check=True)
                times[mode].append([float(x) for x in done.stdout.split()])
        for holder in holders:
            holder.close()
        for mode, runs in times.items():
            columns = []
            for index, part in enumerate(PARTS):
                values = sorted(run[index] for run in runs)
                columns.append(f"{part} {statistics.median(values):.3f}/{values[int(len(values) * 0.9)]:.3f}")
            print(f"  {mode:<6} {'another connection open' if other_open else 'alone':<24} p50/p90: {', '.join(columns)}")
    print(f"  {load()}")


if __name__ == "__main__":
    main()
