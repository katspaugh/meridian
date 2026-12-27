#!/usr/bin/env python3
"""How long does the hook of an Interrupt take when it reads Claude's transcript for a queued prompt?

Usage: env -u MERIDIAN_HOME queue_cost.py BUILD_APP     (BUILD_APP: build.sh's Meridian.app; about a minute and a half)

A made-up transcript of each size, half of it one line of 4 KB after another and the rest lines of 1 MB, is given to the hook of an
Interrupt: to `meridian hook` and to `streams.py hook`, while a core owns the tables and while they are Python's, in data folders of its own.
With Python's tables `meridian hook` hands the event on to streams.py, which reads the transcript once more. The
file has been read before, so the disk is not measured. "no note": no prompt came in the turn, so the file is not read. Each time is
the median of 7. The state after it is Ready when the transcript was read to its end, and Working when it was too large or too slow.

Then the hook of a prompt that comes in a turn, 60 times for each: how long it still runs after the time that the note gets. Claude
lets the prompt into its queue when the hook has ended (claude_queued.py, slow-prompt and flight), and its transcript cuts that time
to a millisecond. So more than one millisecond here means that no prompt can enter before the time of its own note.
"""
import contextlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

SIZES = (0, 10, 100, 250, 260)  # MB
KEY = "t-1"
PYTHON = ["/usr/bin/python3"]


def line(operation, at):
    return json.dumps(dict(type="queue-operation", operation=operation, content="Also this.",
                           timestamp=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(at)) + ".500Z")) + "\n"


def main(app):
    resources, program = Path(app).resolve() / "Contents/Resources", Path(app).resolve() / "Contents/Helpers/meridian"
    temp = Path(tempfile.mkdtemp(prefix="mqc.", dir="/tmp")).resolve()
    core = None
    try:
        path, homes = temp / "transcript.jsonl", {}
        for owner in ("python", "core"):
            homes[owner] = temp / owner
            (homes[owner] / "user").mkdir(parents=True)
            env = dict(HOME=str(homes[owner] / "user"), MERIDIAN_HOME=str(homes[owner]), PATH="/usr/bin:/bin", TMPDIR=str(temp), PYTHONDONTWRITEBYTECODE="1")
            code = "import sys; sys.path.insert(0, sys.argv[1]); import streams; streams.database().close()"
            subprocess.run(["/usr/bin/python3", "-c", code, str(resources)], env=env, check=True)
            if owner == "core":
                core = subprocess.Popen([program, "serve"], env=env, stdin=subprocess.PIPE)
                time.sleep(1)
            else:
                (homes[owner] / "activity-owner").write_text("python\n")
            with contextlib.closing(sqlite3.connect(homes[owner] / "activity.sqlite", timeout=10)) as db, db:
                db.execute("INSERT INTO workstream_terminals VALUES (?,?,'claude','Claude')", (KEY, KEY))
                db.execute("INSERT INTO activity VALUES (?,'s','Working','Busy',NULL)", (KEY,))
            homes[owner] = homes[owner], env
        size = 0
        small, large = json.dumps(dict(type="assistant", text="x" * 4000)) + "\n", json.dumps(dict(type="user", text="y" * 1_000_000)) + "\n"
        for size in SIZES:
            since = time.time() - 60
            with path.open("w") as file:
                file.write(line("enqueue", since + 5))
                for text in (small, large):
                    for _ in range(size * 500_000 // len(text)):
                        file.write(text)
                file.write(line("remove", since + 10))
            path.read_bytes()
            for owner, command in ((owner, command) for owner in ("core", "python") for command in ([program], [*PYTHON, resources / "streams.py"])):
                home, env = homes[owner]
                for noted in (True, False):
                    times, states = [], set()
                    for _ in range(7):
                        with contextlib.closing(sqlite3.connect(home / "activity.sqlite", timeout=10)) as db, db:
                            db.execute("UPDATE activity SET state='Working',detail='Busy'")
                            db.execute("DELETE FROM manager_settings WHERE key LIKE 'claude_%'")
                            if noted:
                                db.execute("INSERT INTO manager_settings VALUES (?,?)", ("claude_queued:" + KEY, f"{since!r} 1 {since!r}"))
                        event = dict(session_id="s", hook_event_name="Interrupt", reason="stop", transcript_path=str(path))
                        began = time.monotonic()
                        subprocess.run([*command, "hook", KEY, "s"], input=json.dumps(event).encode(), env=env, check=True, capture_output=True)
                        times.append(time.monotonic() - began)
                        with contextlib.closing(sqlite3.connect(home / "activity.sqlite", timeout=10)) as db:
                            states.add(db.execute("SELECT state FROM activity").fetchone()[0])
                    name = f"{'meridian' if command == [program] else 'streams.py'} hook, {'the core' if owner == 'core' else 'Python'}'s tables".ljust(34)
                    print(f"{path.stat().st_size / 1e6:6.1f} MB  {name} {'a prompt noted' if noted else 'no note       '}  "
                          f"{statistics.median(times) * 1000:6.1f} ms (at most {max(times) * 1000:.1f})  {'/'.join(sorted(states))}", flush=True)
        for owner, command in ((owner, command) for owner in ("core", "python") for command in ([program], [*PYTHON, resources / "streams.py"])):
            home, env = homes[owner]
            left = []
            for _ in range(60):
                with contextlib.closing(sqlite3.connect(home / "activity.sqlite", timeout=10)) as db, db:
                    db.execute("UPDATE activity SET state='Working',detail='Busy'")
                    db.execute("DELETE FROM manager_settings WHERE key LIKE 'claude_%'")
                event = dict(session_id="s", hook_event_name="UserPromptSubmit", prompt="Also this.")
                subprocess.run([*command, "hook", KEY, "s"], input=json.dumps(event).encode(), env=env, check=True, capture_output=True)
                ended = time.time()
                with contextlib.closing(sqlite3.connect(home / "activity.sqlite", timeout=10)) as db:
                    note, = db.execute("SELECT value FROM manager_settings WHERE key=?", ("claude_queued:" + KEY,)).fetchone()
                left.append((ended - float(note.split()[2])) * 1000)
            name = f"{'meridian' if command == [program] else 'streams.py'} hook, {'the core' if owner == 'core' else 'Python'}'s tables".ljust(34)
            print(f"{name} a queued prompt's hook ends {min(left):.1f} ms at least after the time of its note, the median is {statistics.median(left):.1f}", flush=True)
    finally:
        if core:
            core.communicate(timeout=15)
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) != 2 or os.environ.get("MERIDIAN_HOME"):
        sys.exit(__doc__)
    main(sys.argv[1])
