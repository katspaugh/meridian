#!/usr/bin/env python3
"""Do an older version and this one work together after a queued prompt, whichever of the two is the hook and which the core?

Usage: env -u MERIDIAN_HOME queue_versions.py OLD NEW     (each a folder with Sources and the program core/target/debug/meridian: OLD a
       copy of the commit before the note got its number, NEW this checkout; about 20 seconds)

In a data folder of its own a prompt comes in a turn, a made-up transcript says that it was taken, and Esc follows. Only when both the
hook and whoever writes the tables are new may the terminal be Ready. Else it stays Working, as before, and nothing fails. Then Stop
and the next turn, which Esc ends for every pair. An older core writes a note without a number, so the new hook never sends it the
field; "sent old" writes the number into the note, and the line in the event log shows that the field came. `python` is the hook `streams.py hook` while the tables are Python's.
"""
import concurrent.futures
import contextlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time


def played(folders, first, second):
    temp = Path(tempfile.mkdtemp(prefix="mqv.", dir="/tmp")).resolve()
    core = None
    try:
        (temp / "user").mkdir()
        (temp / "home").mkdir()
        env = dict(HOME=str(temp / "user"), MERIDIAN_HOME=str(temp / "home"), PATH="/usr/bin:/bin", TMPDIR=str(temp), PYTHONDONTWRITEBYTECODE="1")
        python = first.startswith("python")
        writer, hook = folders[second.split()[-1]], folders[first.split()[-1]]
        code = "import sys; sys.path.insert(0, sys.argv[1]); import streams; streams.database().close()"
        subprocess.run(["/usr/bin/python3", "-c", code, str(writer / "Sources")], env=env, check=True)
        with contextlib.closing(sqlite3.connect(temp / "home/activity.sqlite")) as db, db:
            db.execute("INSERT INTO workstream_terminals VALUES ('t-1','t-1','claude','Claude')")
            db.execute("INSERT INTO activity VALUES ('t-1','s','Ready','Claude is ready for a prompt.',NULL)")
        if python:
            (temp / "home/activity-owner").write_text("python\n")
        else:
            # The program looks for the bridge beside itself.
            for name, folder in (("hook", hook), ("core", writer)):
                (temp / name / "Contents/Helpers").mkdir(parents=True)
                shutil.copy(folder / "core/target/debug/meridian", temp / name / "Contents/Helpers/meridian")
                (temp / name / "Contents/Resources").symlink_to(folder / "Sources")
            core = subprocess.Popen([temp / "core/Contents/Helpers/meridian", "serve"], env=env, stdin=subprocess.PIPE)
            time.sleep(1.5)
        path = temp / "transcript.jsonl"
        path.touch()

        def send(name, by=hook, **event):
            command = ["/usr/bin/python3", by / "Sources/streams.py"] if python else [temp / "hook/Contents/Helpers/meridian"]
            done = subprocess.run([*command, "hook", "t-1", "s"], env=env, capture_output=True, text=True,
                                  input=json.dumps(dict(event, hook_event_name=name, session_id="s", transcript_path=str(path))))
            if done.returncode or done.stderr:
                raise RuntimeError(f"{name}: {done.returncode} {done.stderr[-300:]}")
            with contextlib.closing(sqlite3.connect(temp / "home/activity.sqlite", timeout=10)) as db:
                return db.execute("SELECT state FROM activity").fetchone()[0]

        def queue(operation):
            now = time.time()
            with path.open("a") as file:
                file.write(json.dumps(dict(type="queue-operation", operation=operation, content="Also this.",
                                           timestamp=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + f".{int(now % 1 * 1000):03d}Z")) + "\n")
        # With Python's tables the version changes in the turn: `first` notes the prompt, and `second` handles the rest.
        rest = writer if python else hook
        send("UserPromptSubmit", prompt="Go")
        send("UserPromptSubmit", prompt="Also this.")
        queue("enqueue")
        queue("remove")
        send("PreToolUse", rest, tool_name="Read", tool_input={})
        with contextlib.closing(sqlite3.connect(temp / "home/activity.sqlite", timeout=10)) as db:
            note, = db.execute("SELECT value FROM manager_settings WHERE key='claude_queued:t-1'").fetchone()
        if second == "sent old":
            with contextlib.closing(sqlite3.connect(temp / "home/activity.sqlite", timeout=10)) as db, db:
                note = f"{time.time() - 60!r} 1 {time.time() - 60!r}"
                db.execute("UPDATE manager_settings SET value=? WHERE key='claude_queued:t-1'", (note,))
        esc = send("Interrupt", rest, reason="stop")
        send("Stop", rest, last_assistant_message="Done.")
        send("UserPromptSubmit", rest, prompt="Go")
        after = send("Interrupt", rest, reason="stop")
        time.sleep(0.5)
        lines = [line for file in (temp / "home/events").glob("*.jsonl") for line in map(json.loads, file.open())]
        failed, came = [line for line in lines if "failed" in line], any("queue" in line["event"] for line in lines)
        fine = (esc, after, failed, came) == ("Ready" if (first, second) == ("new", "new") else "Working", "Ready", [], second in ("sent old",) or (first, second) == ("new", "new"))
        return fine, (f"{'ok  ' if fine else 'FAIL'} {'noted by' if python else 'hook'} {first:10} {'then' if python else 'core'} {second:10} "
              f"the note has {'a number' if ' ' in note else 'no number'}; after Esc: {esc}; after Esc in the next turn: {after}; failed hooks: {len(failed)}; the field queue {'came' if came else 'did not come'}")
    finally:
        if core:
            core.communicate(timeout=15)
        shutil.rmtree(temp, ignore_errors=True)


def main(old, new):
    folders = dict(old=Path(old).resolve(), new=Path(new).resolve())
    pairs = [(hook, core) for hook in folders for core in folders] + [("python old", "python new"), ("python new", "python old"), ("new", "sent old")]
    with concurrent.futures.ThreadPoolExecutor(len(pairs)) as pool:
        found = list(pool.map(lambda pair: played(folders, *pair), pairs))
    print("\n".join(text for _, text in found))
    good = all(fine for fine, _ in found)
    print("PASS" if good else "FAIL")
    return 0 if good else 1


if __name__ == "__main__":
    if len(sys.argv) != 3 or os.environ.get("MERIDIAN_HOME"):
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
