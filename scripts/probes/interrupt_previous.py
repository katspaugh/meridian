#!/usr/bin/env python3
"""Whether the previous app version still works after an Interrupt and a compaction, on the new version's database and settings.

Usage: interrupt_previous.py PREVIOUS_APP NEW_APP     (two builds of Meridian.app; only read. The previous one is main's 3654dc4,
which does not know the event Interrupt)

Per owner of the tables, in a data folder of its own: the new app's hooks get a compaction, an Esc and a refusal in a turn with a
prompt queued, which it notes in the database, and then a refusal that ends the next turn. Then the previous app
takes the folder over: its sidebar lists the terminal, and its hooks get a prompt, a permission prompt, the Interrupt that
a session with the new settings still sends, and the next prompt. An event that it does not know must change no row and
stop nothing. The new app then goes on with the same folder. Claude must be given the workstream's context at the compaction too,
the same from both apps. Exits with 1 when anything is not as it should be.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time

PROMPT = dict(hook_event_name="UserPromptSubmit", prompt="Go")
ASKS = dict(hook_event_name="PermissionRequest", tool_name="Bash", tool_input={"command": "ls"})
NO = dict(hook_event_name="Interrupt", reason="permission_denied", source="user", via="terminal")
CALL, FAILS = dict(ASKS, hook_event_name="PreToolUse"), dict(hook_event_name="StopFailure", error_details="Overloaded.")
ESC, COMPACT = dict(NO, reason="stop"), dict(hook_event_name="SessionStart", source="compact")
READY = ("Ready", "Claude is ready for a prompt.")
WORKING, NEEDS = ("Working", "Claude is working on your request."), ("Needs you", "Permission requested for Bash.")
ENDED, FAILED = ("Ready", "Turn interrupted."), ("Needs you", "Overloaded.")


def main(old, new):
    good = True
    for owner in ("python", "core"):
        with tempfile.TemporaryDirectory(prefix="prev.", dir="/tmp") as temp:
            home = Path(temp) / "home"
            home.mkdir(mode=0o700)
            env = dict(HOME=temp, MERIDIAN_HOME=str(home), PATH="/usr/bin:/bin", USER=os.environ["USER"], PYTHONDONTWRITEBYTECODE="1")
            contexts = []
            if owner == "python":
                (home / "activity-owner").write_text("python")

            def bridge(app, *args):
                return subprocess.run(["/usr/bin/python3", app / "Contents/Resources/streams.py", *args], env=env, check=True,
                                      capture_output=True, text=True).stdout.strip()
            key = bridge(new, "create", "Probe", temp, "", "claude")
            bridge(new, "list")  # Makes the database.
            # The sidebar shows the state of a terminal whose host listens. This one only does that.
            folder = Path(f"/tmp/meridian-{hashlib.sha256(str(home.resolve()).encode()).hexdigest()[:12]}-{os.getuid()}")
            folder.mkdir(mode=0o700, exist_ok=True)
            host = socket.socket(socket.AF_UNIX)
            host.bind(str(folder / key))
            host.listen(100)
            with contextlib.closing(sqlite3.connect(home / "activity.sqlite", timeout=10)) as db, db:
                db.execute("INSERT OR REPLACE INTO activity VALUES (?,'s','Ready','Claude is ready for a prompt.',NULL)", (key,))
            for app, title, steps in ((new, "new", ((PROMPT, WORKING), (COMPACT, WORKING), (PROMPT, WORKING), (ESC, WORKING), (CALL, WORKING), (ASKS, NEEDS), (NO, WORKING),
                                                    (FAILS, FAILED), (PROMPT, WORKING), (CALL, WORKING), (ASKS, NEEDS), (NO, ENDED))),
                                      (old, "previous", ((PROMPT, WORKING), (ASKS, NEEDS), (NO, NEEDS), (PROMPT, WORKING), (ESC, WORKING), (COMPACT, READY), (PROMPT, WORKING))),
                                      (new, "new", ((ASKS, NEEDS), (NO, ENDED), (PROMPT, WORKING), (ESC, ENDED)))):
                core = None
                if owner == "core":
                    (home / "core.sock").unlink(missing_ok=True)
                    core = subprocess.Popen([app / "Contents/Helpers/meridian", "serve"], env=env, stdin=subprocess.PIPE,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    end = time.monotonic() + 20
                    while not (home / "core.sock").exists() and time.monotonic() < end:
                        time.sleep(0.05)
                try:
                    with contextlib.closing(sqlite3.connect(home / "activity.sqlite", timeout=10)) as db:
                        found = db.execute("SELECT state,detail FROM activity WHERE id=?", (key,)).fetchone()
                        listed = [(item["state"], item["detail"]) for stream in json.loads(bridge(app, "list")) for item in stream["terminals"] if item["id"] == key]
                        right = listed == [found]
                        good = good and right
                        print(f"{'ok  ' if right else 'FAIL'} {owner:6} {title:8} takes over at {found}; its sidebar shows {listed}")
                        for event, expected in steps:
                            done = subprocess.run([app / "Contents/Helpers/meridian", "hook", key, "s"], env=env, capture_output=True,
                                                  input=json.dumps(dict(event, session_id="s")).encode(), timeout=60)
                            row = db.execute("SELECT state,detail FROM activity WHERE id=?", (key,)).fetchone()
                            fails = title == "previous" and event["hook_event_name"] == "Interrupt"  # Before it writes. Claude ignores the exit code of this hook.
                            right = row == expected and done.returncode == (1 if fails else 0)
                            try:
                                who, = db.execute("SELECT owner FROM activity_owner").fetchone()
                            except sqlite3.OperationalError:
                                who = "python"  # No core has made its tables.
                            right = right and who == owner
                            if event is COMPACT:
                                told = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"].replace(str(app), "APP")
                                contexts.append(told)
                                right = right and "Beads" in told and told == contexts[0]
                                print(f"       it gives Claude {len(told)} characters of context, {'the same as' if told == contexts[0] else 'OTHER than'} the first time")
                            good = good and right
                            print(f"{'ok  ' if right else 'FAIL'}   {title:8} {event['hook_event_name']:17} exit {done.returncode} -> owner {who}, {row[0]}: {row[1]} "
                                  f"{done.stderr.decode().strip().splitlines()[-1:] or ''}")
                finally:
                    if core:
                        core.stdin.close()
                        try:
                            core.wait(10)
                        except subprocess.TimeoutExpired:
                            core.terminate()
                            core.wait()
            host.close()
            shutil.rmtree(folder)  # Named after this run's own data folder.
    print("PASS" if good else "FAIL")
    return 0 if good else 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(*(Path(arg).resolve() for arg in sys.argv[1:])))
