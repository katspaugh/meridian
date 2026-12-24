#!/usr/bin/env python3
"""Upgrade copies of the real activity.sqlite to the numbered schema, and check that nothing is lost.

Usage: scripts/probes/activity_schema_live.py [SCRATCH [SOURCE]]
SOURCE defaults to the live ~/Library/Application Support/Meridian/activity.sqlite. It is opened read-only twice: once
for its journal mode and version, once to copy it with SQLite's backup API. Every experiment works on copies of that
copy inside SCRATCH, a path that does not exist yet, outside the live data folder: the probe makes it, or one with
mkdtemp when none is given, and deletes only folders it made in this run. Only table names, row counts and digests
are printed, never row contents.

Sections: the upgrade of one copy, ten processes opening a copy at its present version at once (three of them the
older code), SIGKILL at every named step and at sampled statements and moments, the older code reading and writing the
upgraded copy, and the cost of an open before and after on the same rows, in alternating runs. The upgrade goes from
the copy's version to this checkout's LATEST: from 1 to 2 for the live database of 2026-12-24.
"""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import random
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

REPOSITORY = Path(__file__).resolve().parents[2]
LIVE = Path.home() / "Library/Application Support/Meridian"
# The parent of the change, and the older code that must keep working on the upgraded copy: version 2's base, which
# the installed app runs. (Version 1 was measured with 3f851cd and 5da96ac.)
BEFORE, OLD = "25d6e4a", "25d6e4a"
LATEST = int(next(line.split("=")[1] for line in (REPOSITORY / "Sources/activity_schema.py").read_text().splitlines()
                  if line.startswith("LATEST =")))


def steps(start):
    """The named steps of an upgrade from version start, in order."""
    return (["locked", "backup progress", "backup progress#5", "backup copied", "backup saved"]
            + [f"migration {n}" for n in range(start + 1, LATEST + 1)] + ["versioned", "committed", "wal"])
PYTHON = "/usr/bin/python3"

# Runs in a child: open the database with the Sources in argv[1], stopping where argv[2] says.
#   "" never stops; "step NAME[#N]" stops at the Nth call of activity_schema.step(NAME);
#   "statement K" stops before the Kth SQL statement; "count" prints how many statements a full open ran.
OPEN = r"""
import os, signal, sqlite3, sys, time
sys.path.insert(0, sys.argv[1])
import streams
mode, seen = sys.argv[2], {"statements": 0}
def die():
    os.kill(os.getpid(), signal.SIGKILL)
try:
    import activity_schema
except ImportError:  # Code from before the change.
    activity_schema = None
name, _, nth = mode[5:].partition("#") if mode.startswith("step ") else ("", "", "")
def step(called):
    seen[called] = seen.get(called, 0) + 1
    if called == name and seen[name] == int(nth or 1):
        die()
if activity_schema:
    activity_schema.step = step
if mode.startswith("statement ") or mode == "count":
    limit, connect = int(mode.split()[1]) if mode != "count" else 0, sqlite3.connect
    def counted(*args, **kwargs):
        db = connect(*args, **kwargs)
        def trace(statement):
            seen["statements"] += 1
            if seen["statements"] == limit:
                die()
        db.set_trace_callback(trace)
        return db
    sqlite3.connect = counted
if len(sys.argv) > 3:
    open(sys.argv[3], "w").close()
    while os.path.exists(sys.argv[3]):
        time.sleep(0.001)
started = time.perf_counter()
streams.database().close()
print(seen["statements"] if mode == "count" else
      f"{time.perf_counter() - started:.6f}" + (" backup saved" if seen.get("backup saved") else ""))
"""

# Runs in a child with the older Sources: its database(), its own functions, then one row written to every table.
OLD_CODE = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
import streams, manager_store, workflow_data, workstream_review, linear_workstreams as linear, workstream_links as links
with streams.database() as db:
    counts = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    manager_store.state(db)
    linear.cards(db)
    workstream_review.history(db, "mx-probe")
    manager_store.set_setting(db, "probe_old_code", "1")
    manager_store.record_event(db, "mx-probe", "mx-probe", "probe", "tell", "Old code wrote this.")
    links.save(db, "mx-probe", "pr", "Probe", "https://example.invalid/pull/1")
    workflow_data.record_merge(db, "mx-probe", "https://example.invalid/pull/1", "probe", time.time())
    written = 0
    for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence'").fetchall():
        info = list(db.execute(f"PRAGMA table_info({table})"))
        values = [9_000_000 + c[0] if "INT" in c[2].upper() else 0.5 if "REAL" in c[2].upper() else f"probe {c[0]}"
                  for c in info]
        db.execute(f"INSERT OR REPLACE INTO {table} VALUES ({','.join('?' * len(info))})", values)
        written += 1
print(f"older code: read {len(counts)} tables, wrote through its own functions and one row to each of {written} tables")
"""


def checkout(commit, scratch):
    folder = scratch / f"tree-{commit}"
    if not folder.exists():
        folder.mkdir()
        archive = subprocess.run(["git", "archive", commit, "Sources"], cwd=REPOSITORY, capture_output=True, check=True)
        subprocess.run(["tar", "-x", "-C", folder], input=archive.stdout, check=True)
    return folder / "Sources"


MADE = set()  # The homes this run made, the only folders it deletes.


def copy(source, home, read_only=False):
    """A copy of source as home/activity.sqlite, made with the backup API. home is replaced only if this run made it."""
    if home in MADE:
        shutil.rmtree(home)
    home.mkdir(mode=0o700)  # Fails if something this run did not make is there.
    MADE.add(home)
    target = home / "activity.sqlite"
    uri = source.absolute().as_uri() + ("?mode=ro" if read_only else "")
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db, closing(sqlite3.connect(target)) as out:
        db.backup(out)
        out.execute("PRAGMA journal_mode=DELETE")
    os.chmod(target, 0o600)
    return target


def child(sources, home, mode="", ready=None, script=OPEN):
    args = [PYTHON, "-c", script, str(sources), mode] + ([str(ready)] if ready else [])
    return subprocess.Popen(args, env=dict(os.environ, MERIDIAN_HOME=str(home), HOME=str(home)), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)


def finish(process, timeout=120):
    output = process.communicate(timeout=timeout)[0]
    return process.returncode, output.strip()


def tables(db):
    return [name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]


def columns(db):
    return {t: [c[1] for c in db.execute(f"PRAGMA table_info({t})")] for t in tables(db)}


def digest(path, shape=None):
    """Each table's row count and a SHA-256 of its rows in rowid order, limited to the columns in shape."""
    with closing(reader(path)) as db:
        shape = shape or columns(db)
        result = {}
        for table, names in shape.items():
            h, count = hashlib.sha256(), 0
            for row in db.execute(f"SELECT {', '.join(names)} FROM {table} ORDER BY rowid"):
                h.update(repr(row).encode())
                count += 1
            result[table] = (count, h.hexdigest())
        return result


def reader(path):
    # Scratch copies only. A read-only open of a WAL file fails while no other connection keeps its -shm file.
    db = sqlite3.connect(path, timeout=30)
    db.execute("PRAGMA query_only=ON")
    return db


def facts(path):
    with closing(reader(path)) as db:
        return (db.execute("PRAGMA user_version").fetchone()[0], db.execute("PRAGMA journal_mode").fetchone()[0],
                db.execute("PRAGMA integrity_check").fetchone()[0])


def leftovers(home):
    folder = home / "backups"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def check(home, expected, shape, label):
    """After a kill: the next open succeeds, and every row of the copy and of its one backup is unchanged."""
    code, output = finish(child(NEW, home))
    path = home / "activity.sqlite"
    version, mode, integrity = facts(path)
    same = digest(path, shape) == expected and reasons_match(path)
    backup = home / f"backups/activity-v{START}.sqlite"
    backup_same = backup.exists() and digest(backup, shape) == expected
    ok = code == 0 and version == LATEST and integrity == "ok" and same and backup_same and \
        leftovers(home) == [f"activity-v{START}.sqlite"]
    print(f"  {label:<28} next open exit={code} version={version} {mode} integrity={integrity} rows same={same} "
          f"backups={leftovers(home)} backup rows same={backup_same} -> {'ok' if ok else 'FAILED ' + output}")
    return ok


def reasons_match(path):
    """Version 2 starts its reasons from agent_errors: one "error" for each of its rows."""
    with closing(reader(path)) as db:
        names = tables(db)
        if "activity_reasons" not in names:
            return LATEST < 2
        errors = db.execute("SELECT id, detail, 'error' FROM agent_errors ORDER BY id").fetchall()
        return db.execute("SELECT id, detail, reason FROM activity_reasons ORDER BY id").fetchall() == errors


def fresh_open(sources, path):
    """One open, as a hook does it: database(), one SELECT and close in a new process. Returns the ms it took."""
    script = OPEN.replace("streams.database().close()",
                          "db = streams.database(); db.execute('SELECT count(*) FROM activity').fetchone(); db.close()")
    return float(finish(child(sources, path.parent, script=script))[1].split()[0]) * 1000


def load():
    return "load average " + " ".join(f"{x:.1f}" for x in os.getloadavg())


# Runs in a child: 300 opens in one process, as above. Prints the median and 90th percentile in ms of the wall time
# and of the CPU time the process spent, user and system, which the load from other processes leaves out.
LOOP = r"""
import statistics, sys, time
sys.path.insert(0, sys.argv[1])
import streams
wall, cpu = [], []
for _ in range(300):
    started, used = time.perf_counter(), time.process_time()
    db = streams.database(); db.execute('SELECT count(*) FROM activity').fetchone(); db.close()
    wall.append((time.perf_counter() - started) * 1000)
    cpu.append((time.process_time() - used) * 1000)
print(" ".join(f"{statistics.median(t):.3f} {sorted(t)[270]:.3f}" for t in (wall, cpu)))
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


def main(scratch=None, source=LIVE / "activity.sqlite"):
    global NEW, START
    scratch, source = fresh(scratch), Path(source)
    NEW, before, old = REPOSITORY / "Sources", checkout(BEFORE, scratch), checkout(OLD, scratch)
    started = time.monotonic()
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPOSITORY, capture_output=True, text=True).stdout
    dirty = subprocess.run(["git", "status", "--short"], cwd=REPOSITORY, capture_output=True, text=True).stdout
    print(f"Sources: new from the working tree at {head.strip()} ({'with changes' if dirty.strip() else 'clean'}), "
          f"before from {BEFORE}, old code from {OLD}")

    with closing(sqlite3.connect(source.absolute().as_uri() + "?mode=ro", uri=True, timeout=30)) as live:
        live_mode = live.execute("PRAGMA journal_mode").fetchone()[0]
        live_version = live.execute("PRAGMA user_version").fetchone()[0]
    START = live_version
    copied = time.monotonic()
    master = copy(source, scratch / "master", read_only=True) if source != scratch / "master/activity.sqlite" else source
    print(f"Copied {source.name} ({source.stat().st_size / 1e6:.1f} MB, journal_mode={live_mode}, "
          f"user_version={live_version}) read-only with the backup API in {time.monotonic() - copied:.2f} s")
    with closing(sqlite3.connect(master)) as db:
        shape = columns(db)
    expected = digest(master, shape)
    print(f"Tables: {len(expected)}, rows: {sum(c for c, _ in expected.values())}, integrity: {facts(master)[2]}")

    print("\n1. One upgrade")
    home = scratch / "upgrade"
    copy(master, home)
    code, output = finish(child(NEW, home))
    path = home / "activity.sqlite"
    version, mode, integrity = facts(path)
    after = digest(path, shape)
    with closing(sqlite3.connect(path)) as db:
        grown = {t: [c for c in names if c not in shape.get(t, [])] for t, names in columns(db).items()}
    print(f"  exit={code}, database() took {float(output.split()[0]):.3f} s, version={version}, journal_mode={mode}, integrity={integrity}")
    print(f"  {'table':<28} {'rows before':>11} {'rows after':>10}  content")
    for table in sorted(expected):
        (count, h), (count_after, h_after) = expected[table], after[table]
        print(f"  {table:<28} {count:>11} {count_after:>10}  {'same' if h == h_after else 'DIFFERENT'}")
    print(f"  every table same: {after == expected}; new tables: {sorted(set(grown) - set(shape)) or 'none'}; "
          f"new columns: {({t: c for t, c in grown.items() if c and t in shape}) or 'none'}")
    backup = home / f"backups/activity-v{START}.sqlite"
    print(f"  backup: {leftovers(home)}, rows same as before: {digest(backup, shape) == expected}, "
          f"mode {oct(os.stat(backup).st_mode & 0o777)}")
    with closing(reader(path)) as db:
        counted = db.execute("SELECT count(*) FROM activity_reasons").fetchone()[0] if LATEST >= 2 else 0
    print(f"  reasons: {counted}, one for each row of agent_errors: {reasons_match(path)}")

    print(f"\n2. Ten processes with this change and three with {OLD} open a version {START} copy at once")
    home = scratch / "ten"
    copy(master, home)
    ready = [home / f"ready-{n}" for n in range(13)]
    processes = [child(NEW if n < 10 else old, home, ready=r) for n, r in enumerate(ready)]
    deadline = time.monotonic() + 60
    while not all(r.exists() for r in ready) and time.monotonic() < deadline:
        time.sleep(0.01)
    for r in ready:
        r.unlink()
    results = [finish(p) for p in processes]
    print(f"  exit codes: {[c for c, _ in results]}; database() seconds: {[f'{float(o.split()[0]):.3f}' for _, o in results]}")
    print(f"  processes that saved the backup: {sum(o.endswith('backup saved') for _, o in results)}")
    version, mode, integrity = facts(home / "activity.sqlite")
    print(f"  version={version} {mode} integrity={integrity}; backups: {leftovers(home)}; "
          f"rows same: {digest(home / 'activity.sqlite', shape) == expected}")

    print("\n3. SIGKILL during the upgrade, then the next open")
    home = scratch / "kill"
    copy(master, home)
    statements = int(finish(child(NEW, home, "count"))[1])
    print(f"  a full upgrade of this copy runs {statements} SQL statements")
    passed = total = 0
    points = [f"step {name}" for name in steps(START)] + \
             [f"statement {k}" for k in sorted({1, 2, statements} | set(random.sample(range(3, statements), 9)))]
    for point in points:
        copy(master, home)
        code, output = finish(child(NEW, home, point))
        total += 1
        if code != -signal.SIGKILL:
            print(f"  {point:<28} was not killed: exit={code} {output} -> FAILED")
            continue
        passed += check(home, expected, shape, point)
    late = 0
    for delay in sorted(random.uniform(0.0, 0.1) for _ in range(6)):
        for attempt in range(5):  # A process that finished before the signal is no kill: try again, a little earlier.
            copy(master, home)
            ready = home.parent / "kill-ready"
            process = child(NEW, home, "", ready=ready)
            while not ready.exists():
                time.sleep(0.001)
            ready.unlink()  # The child now calls database(); the upgrade takes about 0.1 s.
            time.sleep(delay * 0.7 ** attempt)
            process.send_signal(signal.SIGKILL)
            code, _ = finish(process)
            if code == -signal.SIGKILL:
                break
            late += 1
        else:
            print(f"  {delay * 1000:.0f} ms in: finished before the signal five times")
            continue
        total += 1
        passed += check(home, expected, shape, f"{delay * 0.7 ** attempt * 1000:.0f} ms in")
    print(f"  {passed} of {total} kills left a database that opened and upgraded with every row; "
          f"{late} timed runs finished before their signal and were run again")

    print(f"\n4. The code of {OLD} on the upgraded copy")
    home = scratch / "upgrade"
    code, output = finish(child(old, home, script=OLD_CODE))
    print(f"  exit={code}: {output}")
    version, mode, integrity = facts(home / "activity.sqlite")
    code, _ = finish(child(NEW, home))
    print(f"  then: version={version} {mode} integrity={integrity}; new code opens it: exit={code}")

    print("\n5. Cost of an open on the same rows, before and after, as the median of runs that alternate (ms)")
    v0 = copy(master, scratch / "time-before")
    v1 = copy(master, scratch / "time-after")  # The same rows as before, upgraded by this change.
    finish(child(NEW, v1.parent))
    print(f"  40 fresh processes each, alternating, database(), one SELECT and close in each; {load()}")
    variants = ((f"before ({BEFORE}, version {START})", before, v0),
                (f"after (this change, version {LATEST})", NEW, v1))
    for other_open in (False, True):
        times = {label: [] for label, _, _ in variants}
        holders = [sqlite3.connect(path) for _, _, path in variants] if other_open else []
        for holder in holders:
            holder.execute("SELECT count(*) FROM activity").fetchone()
        for _ in range(40):
            for label, sources, path in variants:
                times[label].append(fresh_open(sources, path))
        for holder in holders:
            holder.close()
        for label, values in times.items():
            print(f"  {label:<46} {'another connection open' if other_open else 'alone':<24} "
                  f"p50 {statistics.median(values):6.2f}  p90 {sorted(values)[int(len(values) * 0.9)]:6.2f}  "
                  f"max {max(values):6.2f}")
    print(f"  {load()}")
    print(f"  300 opens in one process, in five rounds that alternate before and after, as the Mac's load drifts; {load()}")
    variants = ((f"before ({BEFORE}, version {START})", before, v0),
                (f"after (this change, version {LATEST})", NEW, v1))
    for other_open in (False, True):
        rounds = {label: [] for label, _, _ in variants}
        for _ in range(5):
            for label, sources, path in variants:
                holder = sqlite3.connect(path) if other_open else None
                if holder:
                    holder.execute("SELECT count(*) FROM activity").fetchone()
                rounds[label].append([float(x) for x in finish(child(sources, path.parent, script=LOOP))[1].split()])
                if holder:
                    holder.close()
        for label, results in rounds.items():
            middle = [statistics.median(r[i] for r in results) for i in range(4)]
            print(f"  {label:<46} {'another connection open' if other_open else 'alone':<24} "
                  f"wall p50 by round {' '.join(f'{r[0]:.2f}' for r in results)}; median of rounds: "
                  f"wall p50 {middle[0]:.2f} p90 {middle[1]:.2f}, CPU p50 {middle[2]:.2f} p90 {middle[3]:.2f}")
    print(f"  {load()}")
    print(f"\nTook {time.monotonic() - started:.0f} s")


if __name__ == "__main__":
    if len(sys.argv) > 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
