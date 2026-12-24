#!/usr/bin/env python3
"""Time whole `meridian hook` processes with a stand-in core that answers, beside `streams.py hook` for the same event.

Usage: core_hook_times.py [CALLS]    (default 200 of each kind, and a tenth as many of Python's)
Builds the release program, uses a temporary home with 1,300 terminals, and prints the load before and after.
"""
import contextlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "Tests"))
import test_core_hook as test


def once(command, event, env):
    started = time.perf_counter()
    process = subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, close_fds=False)
    process.communicate(event)
    if process.returncode:
        sys.exit(f"{command[0]} exited with {process.returncode}")
    return (time.perf_counter() - started) * 1000


def show(name, program, found):
    found = sorted(found)
    print(f"{name:24} {program:16} {len(found):4} calls  p50 {found[len(found) // 2]:6.1f} ms  "
          f"p95 {found[int(len(found) * .95)]:6.1f} ms  max {found[-1]:6.1f} ms", flush=True)


def load():
    return "load " + " ".join(f"{value:.1f}" for value in os.getloadavg()) + f" on {os.cpu_count()} CPU cores"


def main(calls):
    cargo = test.shutil.which("cargo") or str(Path.home() / ".cargo/bin/cargo")
    subprocess.run([cargo, "build", "-q", "--locked", "--release", "-j", "4", "-p", "meridian-cli", "--bins"],
                   cwd=ROOT / "core", check=True)
    program = Path(os.environ.get("CARGO_TARGET_DIR") or ROOT / "core/target") / "release/meridian"
    with tempfile.TemporaryDirectory() as temp:
        home = Path(temp).resolve() / "m"
        home.mkdir(mode=0o700)
        with patch.object(test.streams, "ROOT", home), contextlib.closing(test.streams.database()) as db, db:
            for number in range(1300):
                db.execute("INSERT INTO workstream_terminals VALUES (?,?,'claude','Claude')", (f"t-{number}", f"s-{number}"))
                db.execute("INSERT INTO activity VALUES (?,'sid','Working',?,NULL)", (f"t-{number}", "x" * 2000))
        env = dict(PATH=os.environ["PATH"], HOME=temp, MERIDIAN_HOME=str(home))
        core = test.Core(home, test.done())
        kinds = {"tool call": (test.bash("make test"), []), "a question's tool call": (test.bash("git log -5 | head"), ["question"]),
                 "finished turn, 100 KB": (dict(session_id="sid", hook_event_name="Stop", last_assistant_message="x" * 100_000), []),
                 "notification": (dict(session_id="sid", hook_event_name="Notification", message="Permission requested."), [])}
        print(load())
        found = {name: [] for name in kinds}
        closed = "tool call, app closed"
        found[closed] = []
        for _ in range(calls):  # In turn, so that a busy moment of the Mac meets every kind.
            # The open app always holds a connection (watch.py). Without one, each call sets up the database's shared
            # memory file again, which is measured on its own.
            with contextlib.closing(sqlite3.connect(home / "activity.sqlite")) as db:
                db.execute("SELECT count(*) FROM activity").fetchone()
                for name, (event, mode) in kinds.items():
                    found[name].append(once([str(program), "hook", "t-700", "sid", *mode], json.dumps(event).encode(), env))
            event, _ = kinds["tool call"]
            found[closed].append(once([str(program), "hook", "t-700", "sid"], json.dumps(event).encode(), env))
        for name, values in found.items():
            show(name, "meridian hook", values)
        if len(core.messages) != calls * len(found):
            sys.exit(f"The core got {len(core.messages)} events, not {calls * len(found)}.")
        python = ["/usr/bin/python3", str(ROOT / "Sources/streams.py"), "hook", "t-700", "sid"]
        event = json.dumps(kinds["tool call"][0]).encode()
        show("tool call", "streams.py hook", [once(python, event, env) for _ in range(max(1, calls // 10))])
        print(load())


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 200)
