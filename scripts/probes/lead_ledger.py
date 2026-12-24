#!/usr/bin/env python3
"""Whether Lead keeps its promises, read from a Meridian data folder without writing to its database.

Usage: lead_ledger.py [HOME] [--hours N] [--bridge STREAMS_PY]
HOME is the data folder, by default the installed app's. Prints the active workstreams without a commitment or a check
time, the questions shown more than once, and, for the last N hours (48 by default), the sweeps started and what came
of Lead's messages and restarts.
Exits 1 when an active workstream has no commitment or no check time.

The workstreams come from the bridge that belongs to HOME, by default the installed one: a newer bridge would upgrade
the database.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

HOME = Path.home() / "Library/Application Support/Meridian"
LOGS = Path.home() / "Library/Logs/Meridian"
BRIDGE = "/Applications/Meridian.app/Contents/Resources/streams.py"
SWEEP = re.compile(r"^(\S+)Z bridge\[\d+\] action=manager-sweep stream=- begin$", re.M)


def when(seconds):
    return datetime.fromtimestamp(seconds).strftime("%d %b %H:%M")


def workstreams(home, bridge):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MERIDIAN", "MUXTEROID", "BEADS", "BD_"))}
    listed = subprocess.run(["/usr/bin/python3", str(bridge), "list"], env=dict(env, MERIDIAN_HOME=str(home)),
                            capture_output=True, text=True, timeout=60)
    if listed.returncode:
        sys.exit(listed.stderr)
    return json.loads(listed.stdout)


def unowned(db, rows):
    """Active workstreams that Lead would lose sight of. It keeps no commitment for questions and sub-workstreams."""
    checks = dict(db.execute("SELECT stream,check_at FROM lead_commitments"))
    return [(row["id"], row.get("title"), "no commitment" if row["id"] not in checks else "no check time")
            for row in rows if row.get("state") != "Done" and row.get("kind") != "question"
            and not row.get("parentStream") and not checks.get(row["id"])]


def repeated(db):
    """Questions with the same workstream, kind and pull request, as [(subject, [(time, text)])]."""
    asked = {}
    for *subject, time, text in db.execute("""SELECT q.stream,q.kind,q.pull,q.asked,a.summary FROM lead_questions q
            LEFT JOIN manager_asks a ON a.id=q.ask ORDER BY q.asked"""):
        asked.setdefault(tuple(subject), []).append((time, text))
    return [(subject, times) for subject, times in asked.items() if len(times) > 1]


def sweeps(logs, since):
    """How many sweeps started in each hour, from the bridge's own log, which is in UTC."""
    hours = {}
    for log in sorted(Path(logs).glob("workstream-*.log")):
        for stamp in SWEEP.findall(log.read_text(errors="replace")):
            start = datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc)
            if start >= since:
                hour = start.astimezone().strftime("%d %b %H:00")
                hours[hour] = hours.get(hour, 0) + 1
    return hours


def actions(db, since):
    """Lead's messages and restarts since a time, as [(time, stream, kind, result)]."""
    return [(time, stream, kind, found or "not checked yet") for time, stream, kind, found in db.execute(
        "SELECT time,stream,kind,found FROM lead_actions WHERE time>=? ORDER BY time, id", (since,))]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("home", nargs="?", type=Path, default=HOME)
    parser.add_argument("--hours", type=float, default=48)
    parser.add_argument("--bridge", default=BRIDGE)
    options = parser.parse_args()
    rows = workstreams(options.home, options.bridge)
    db = sqlite3.connect(f"{(options.home / 'activity.sqlite').resolve().as_uri()}?mode=ro", uri=True)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='lead_actions'").fetchone():
        sys.exit("This database has no ledger yet. Open it with a Meridian that has Lead's ledger first.")

    lost = unowned(db, rows)
    print("Active workstreams Lead does not look after:", len(lost))
    for stream, title, why in lost:
        print(f"  {stream} {title}: {why}")
    twice = repeated(db)
    print("Questions shown more than once:", len(twice))
    for (stream, kind, pull), times in twice:
        print(f"  {stream} {kind} {pull}".rstrip())
        for time, text in times:
            print(f"    {when(time)}  {text}")
    since = datetime.now(timezone.utc) - timedelta(hours=options.hours)
    started = sweeps(LOGS, since)
    print(f"Sweeps in the last {options.hours:g} hours:", sum(started.values()))
    for hour, count in started.items():
        print(f"  {hour}  {count}")
    done = actions(db, since.timestamp())
    print(f"Lead's messages and restarts in the last {options.hours:g} hours:", len(done))
    for time, stream, kind, result in done:
        print(f"  {when(time)}  {stream} {kind}: {result}")
    return bool(lost)


if __name__ == "__main__":
    sys.exit(main())
