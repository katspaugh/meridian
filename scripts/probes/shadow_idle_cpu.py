#!/usr/bin/env python3
"""Measure the core's shadow on a made-up event log of real size: how long it takes to read it, and the CPU it uses in
an idle minute after that.

Usage: scripts/probes/shadow_idle_cpu.py MERIDIAN [SECONDS]     (about 1.5 minutes)
MERIDIAN is the built binary. The log has 14 days, 1,300 terminals and 3,000 subagents. Everything is in a temporary home.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from watch_idle_cpu import cpu

DAYS, LINES, TERMINALS, SUBAGENTS = 14, 1500, 1300, 3000
LIMIT = 0.5  # Percent of one core.


def write_log(home):
    (home / "events").mkdir()
    reply, seen, start = "A made-up reply. " * 60, {}, datetime.now(timezone.utc) - timedelta(days=DAYS)
    for day in range(DAYS):
        begin = (start + timedelta(days=day)).replace(hour=1, minute=0, second=0, microsecond=0)
        with (home / "events" / f"{begin.date()}.jsonl").open("w") as file:
            for number in range(LINES):
                n = day * LINES + number
                terminal, agent = f"t-{n % TERMINALS}", f"a-{n % SUBAGENTS}" if n % 7 == 0 else None
                event = dict(hook_event_name="PostToolUse", tool_name="Read", last_assistant_message=reply)
                rows = dict(activity=["s", "Working", "Claude is continuing.", None], reason=None, tool=None)
                before, after = dict(rows), dict(rows)
                if agent:
                    event["agent_id"], key = agent, (terminal, agent)
                    before["agent"], after["agent"] = seen.get(key), [None, "Working", None, reply]
                    seen[key] = after["agent"]
                line = dict(version=2, time=begin.timestamp() + number * 5, seconds=0.3, provider="claude",
                            terminal=terminal, session="s", event=event, before=before, after=after)
                file.write(json.dumps(line, separators=(",", ":")) + "\n")
    return sum(path.stat().st_size for path in (home / "events").iterdir())


def main(program, window=60.0):
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp).resolve()
        size = write_log(home)
        env = dict(HOME=str(home), MERIDIAN_HOME=str(home), PATH="/usr/bin:/bin")
        status = lambda: subprocess.run([program, "shadow-status"], env=env, capture_output=True, text=True).stdout
        start = time.monotonic()
        shadow = subprocess.Popen([program, "serve", "--shadow"], env=env, stdin=subprocess.PIPE)
        try:
            while f"Events: {DAYS * LINES}," not in status():
                if shadow.poll() is not None or time.monotonic() - start > 300:
                    sys.exit("FAIL: it did not read the log\n" + status())
                time.sleep(0.5)
            print(f"load {os.getloadavg()[0]:.0f}; read {size / 1e6:.0f} MB, {DAYS * LINES} lines, in "
                  f"{time.monotonic() - start:.0f} s, {cpu(shadow.pid)[0]:.1f} s of CPU")
            print(status().rstrip())
            time.sleep(3)
            before, start = cpu(shadow.pid)[0], time.monotonic()
            time.sleep(window)
            used = 100 * (cpu(shadow.pid)[0] - before) / (time.monotonic() - start)
            good = used < LIMIT and "Differences: 0\n" in status() and "Unrecorded changes: 0\n" in status()
            print(f"load {os.getloadavg()[0]:.0f}; idle for {window:.0f} s: {used:.3f}% of one core (limit {LIMIT}%), "
                  f"database {(home / 'shadow.sqlite').stat().st_size / 1e6:.0f} MB")
            print("PASS" if good else "FAIL")
            return 0 if good else 1
        finally:
            shadow.stdin.close()  # The end of the app.
            print("ended with", shadow.wait(timeout=10))


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    sys.exit(main(str(Path(sys.argv[1]).resolve()), *map(float, sys.argv[2:])))
