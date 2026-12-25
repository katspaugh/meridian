#!/usr/bin/env python3
"""Measure what recording a change costs its writer: one pass of the Codex observer, a terminal that becomes a shell,
and twenty workers that vanished, on a database of real size.

Usage: scripts/probes/recorded_changes_cost.py SCRATCH_HOME EARLIER_SOURCES [ROUNDS]     (under a minute)
SCRATCH_HOME comes from scratch_home.py and scratch_activity.py; the probe adds and removes its own rows there.
EARLIER_SOURCES is the Sources folder of the version to compare with. Both run in turn, each round in a new process, so
that they meet the same load. "locked" is the time from the first write of a transaction to its commit, while other
writers wait. Codex is a stand-in that answers at once, so a real pass, which waits for Codex, is slower by far.
"""
import inspect
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time

PASSES = 150
KEY = "probe-codex"


class Codex:
    """A thread whose turn is active. With `asks` it waits for approval in every other pass."""
    def __init__(self, asks):
        self.asks, self.count = asks, 0

    def call(self, method, params):
        if method == "thread/loaded/list":
            self.count += 1
            return dict(data=["thread-1"])
        flags = ["waitingOnApproval"] if self.asks and self.count % 2 else []
        return dict(thread=dict(status=dict(type="active", activeFlags=flags), cwd="/"))


def worker(sources):
    sys.path.insert(0, sources)
    import streams
    import event_log
    locked, started, opened = [], [None], streams.database

    def follow(statement):
        now = time.perf_counter()
        if statement.startswith("BEGIN"):
            started[0] = now
        elif statement.startswith("COMMIT") and started[0]:
            locked.append(now - started[0])

    def database():
        db = opened()
        db.set_trace_callback(follow)
        return db
    streams.database = database
    found = {}

    def measure(name, work, prepare=lambda: None, passes=PASSES):
        times, locks = [], []
        for _ in range(passes):
            prepare()
            locked.clear()
            begin = time.perf_counter()
            work()
            times.append(time.perf_counter() - begin)
            locks.append(sum(locked))
        found[name] = statistics.median(times) * 1e6, statistics.median(locks) * 1e6

    def execute(statement, rows):
        with opened() as db:
            db.executemany(statement, rows)
    gone = [(f"probe-gone-{number}",) for number in range(20)]
    execute("INSERT OR REPLACE INTO workstream_terminals VALUES (?,'probe','codex','Codex')", [(KEY,)])
    execute("INSERT OR REPLACE INTO activity VALUES (?,NULL,'Ready','Opening Codex.',NULL)", [(KEY,)])
    try:
        db = database()
        bridge = dict(bridge=streams) if "bridge" in inspect.signature(streams.codex_session.observe).parameters else {}
        for name, asks in ("observer, no change", False), ("observer, a change each time", True):
            client, cache = Codex(asks), dict(started=time.time())
            measure(name, lambda: streams.codex_session.observe(client, db, KEY, "thread-1", cache, **bridge))

        measure("terminal becomes a shell", lambda: streams.use_shell(KEY), lambda: execute(
            "UPDATE activity SET session='s',state='Working',detail='Busy.' WHERE id=?", [(KEY,)]))

        def vanish():
            rows = [(key, "s", None) for key, in gone]
            if hasattr(streams, "activity_writes"):
                streams.activity_writes.vanished(db, rows, streams.still_gone, bridge=streams)
            elif hasattr(event_log, "change"):
                with event_log.change(streams, "vanished", *(key for key, in gone), db=db):
                    streams.mark_vanished(db, rows)
            else:
                streams.mark_vanished(db, rows)
                db.commit()
        measure("20 workers vanished", vanish, lambda: execute(
            "INSERT OR REPLACE INTO activity VALUES (?,'s','Working','Busy.',NULL)", gone), 40)
    finally:
        execute("DELETE FROM workstream_terminals WHERE id=?", [(KEY,)])
        execute("DELETE FROM activity WHERE id=?", [(KEY,), *gone])
    print(json.dumps(found))


def main(home, earlier, rounds=5):
    home = Path(home).resolve()
    if home == Path.home() / "Library/Application Support/Meridian" or not (home / "activity.sqlite").is_file():
        sys.exit("Give a scratch home with a copied activity.sqlite.")
    versions = dict(before=str(Path(earlier).resolve()), after=str(Path(__file__).resolve().parents[2] / "Sources"))
    results = {}
    print("load averages:", *(f"{value:.0f}" for value in os.getloadavg()))
    with tempfile.TemporaryDirectory() as user:
        env = {key: value for key, value in os.environ.items() if not key.startswith("MERIDIAN_")}
        env.update(MERIDIAN_HOME=str(home), HOME=user)
        for number in range(int(rounds)):
            for version in sorted(versions, reverse=number % 2 == 0):
                done = subprocess.run([sys.executable, __file__, "--worker", versions[version]], env=env,
                                      stdout=subprocess.PIPE, check=True)
                for name, pair in json.loads(done.stdout).items():
                    results.setdefault(name, {}).setdefault(version, []).append(pair)
    print("load averages:", *(f"{value:.0f}" for value in os.getloadavg()))
    print(f"median of {rounds} rounds, µs{'before':>21}{'after':>9}{'locked before':>16}{'after':>9}")
    for name, runs in results.items():
        middle = {version: [statistics.median(column) for column in zip(*pairs)] for version, pairs in runs.items()}
        print(f"{name:32}{middle['before'][0]:>14.0f}{middle['after'][0]:>9.0f}"
              f"{middle['before'][1]:>16.0f}{middle['after'][1]:>9.0f}")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker(sys.argv[2])
    elif len(sys.argv) in (3, 4):
        main(*sys.argv[1:])
    else:
        sys.exit(__doc__)
