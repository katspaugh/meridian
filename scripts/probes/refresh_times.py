#!/usr/bin/env python3
"""Report how long the installed app's sidebar refreshes took, from ~/Library/Logs/Meridian.

Usage: refresh_times.py DAY [SINCE [UNTIL]]    for example: refresh_times.py 2026-12-23 11:38:30
Times are UTC, as in the log. Prints the median, 95th percentile and maximum of each stage, and how long each
bridge action held bridge.lock.
"""
import collections
from datetime import datetime
from pathlib import Path
import re
import sys

LINE = re.compile(r"^(\S+Z) (bridge\[\d+\]) action=(\S+) stream=\S+ (.*)$")
STAGES = {"bd list begin": "bd list", "waiting for bridge.lock": "lock wait", "activity database ready": "assemble"}


def summary(values):
    values.sort()
    pick = lambda q: values[min(len(values) - 1, int(len(values) * q))]
    return f"n={len(values):<6} p50={pick(.5):7.2f} p95={pick(.95):7.2f} max={values[-1]:7.2f}"


def main(day, since="00:00:00", until="24"):
    stages, held, previous, locked = collections.defaultdict(list), collections.defaultdict(list), {}, {}
    for line in (Path.home() / f"Library/Logs/Meridian/workstream-{day}.log").open(errors="replace"):
        match = LINE.match(line)
        if not match or not since <= match[1][11:19] < until:
            continue
        time, process, action, stage = datetime.fromisoformat(match[1].replace("Z", "+00:00")).timestamp(), *match.groups()[1:]
        if stage == "begin":
            # Process IDs are reused, so a new run never continues an older one.
            previous.pop(process, None), locked.pop(process, None)
        if action == "list" and process in previous and previous[process][1] in STAGES:
            stages[STAGES[previous[process][1]]].append(time - previous[process][0])
        previous[process] = time, stage
        if stage == "acquired bridge.lock":
            locked[process] = time
        elif stage == "finished" and process in locked:
            held[action].append(time - locked.pop(process))
    print("Stages of list (seconds)")
    for name, values in stages.items():
        print(f"  {name:10}", summary(values))
    print("bridge.lock held by action (seconds)")
    for action, values in sorted(held.items(), key=lambda item: -sum(item[1])):
        print(f"  {action:10}", summary(values))


if __name__ == "__main__":
    if not 2 <= len(sys.argv) <= 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
