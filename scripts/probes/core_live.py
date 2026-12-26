#!/usr/bin/env python3
"""A real Claude Code session while the core owns the tables: every event that Claude sends has one line in the core's
event log, and the terminal shows the session's end.

Usage: core_live.py MERIDIAN     (the built `meridian`; two short sessions of `claude -p` with Haiku, at the same time)

Each session has all hooks of `streams.settings`, a core and a data folder of its own. One runs `meridian hook`, as new
sessions do, and one `streams.py hook`, as those that were started before the core. Claude is asked to read a file, run a
command, start a subagent and answer. A second hook beside Meridian's keeps what Claude sends, and the log is compared
with that. The data folder has no Beads database, so a handoff is not captured. Prints no path outside the temporary
folder. Exits with 1 when an event has no line, two lines, or one that says its hook failed.
"""
import collections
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
import uuid

ROOT = Path(__file__).resolve().parents[2]
PROMPT = """Do these four things in this order, one tool call at a time. 1. Read the file note.md with the Read tool.
2. Run exactly this shell command once: touch made   3. Start one Explore subagent that lists the files of this folder.
4. Answer with exactly: All done."""
SETTINGS = """import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import streams
helpers = Path(sys.argv[2]) if sys.argv[2] else None
streams.helper_dir = lambda: helpers
with streams.database() as db:
    db.execute("INSERT INTO workstream_terminals VALUES ('t-1','t-1','claude','Claude')")
    db.execute("INSERT INTO activity VALUES ('t-1',?,'Offline','Not started.',NULL)", (sys.argv[3],))
print(streams.settings("t-1", sys.argv[3]))
"""


def wait(condition):
    end = time.monotonic() + 20
    while not condition() and time.monotonic() < end:
        time.sleep(0.05)
    return condition()


def session(temp, built, program):
    """Run one. `program`: with `meridian hook`."""
    data, work, helpers, sid = temp / "data", temp / "work", temp / "app/Helpers", str(uuid.uuid4())
    for folder in (data, work, helpers):
        folder.mkdir(parents=True, mode=0o700)
    (work / "note.md").write_text("A note.\n")
    (temp / "app/Resources").symlink_to(ROOT / "Sources")
    shutil.copy2(built, helpers / "meridian")
    env = {name: value for name, value in os.environ.items()
           if name not in ("CLAUDECODE", "BEADS_DIR") and not name.startswith(("MERIDIAN_", "CLAUDE_CODE_"))}
    env["MERIDIAN_HOME"] = str(data)
    made = subprocess.run(["/usr/bin/python3", "-c", SETTINGS, ROOT / "Sources", helpers if program else "", sid],
                          env=env, capture_output=True, text=True, check=True)
    settings = json.loads(made.stdout)
    for groups in settings["hooks"].values():
        groups.append({"hooks": [{"type": "command", "command": f"cat >> '{temp}/sent'; echo >> '{temp}/sent'"}]})
    core = subprocess.Popen([helpers / "meridian", "serve"], env=env, stdin=subprocess.PIPE)
    try:
        def owner():
            return subprocess.run([helpers / "meridian", "status"], env=env, capture_output=True, text=True).stdout.strip()
        assert wait(lambda: owner() == "Running"), owner()
        done = subprocess.run(["claude", "-p", "--model", "haiku", "--session-id", sid, "--settings", json.dumps(settings),
                               "--setting-sources", "", "--allowedTools", "Bash Read Agent Task", "--max-turns", "12", PROMPT],
                              cwd=work, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240)
        time.sleep(2)  # The core looks for whole lines once a second.
        status = owner()
    finally:
        core.communicate(timeout=30)
    with contextlib.closing(sqlite3.connect(data / "activity.sqlite")) as db:
        rows = db.execute("SELECT session,state,detail FROM activity").fetchone(), db.execute("SELECT role,state FROM agents").fetchall()
        writer = db.execute("SELECT owner,(SELECT count(*) FROM core_log WHERE id IS NOT NULL) FROM activity_owner").fetchone()
    sent = [json.loads(text) for text in (temp / "sent").read_text().splitlines() if text.strip()]
    lines = [json.loads(text) for path in (data / "events").glob("*.jsonl") for text in path.read_text().splitlines()]
    return sid, done, status, rows, writer, sent, lines, (work / "made").exists()


def shown(line):
    rows = [(line[side].get("activity") or [None] * 4)[1:3] for side in ("before", "after")]
    return " -> ".join(f"{state}: {(detail or '').splitlines()[0][:60] if detail else ''}" for state, detail in rows)


def main(built):
    wrong = 0
    names = {True: "meridian hook", False: "streams.py hook, a session from before the core"}
    with tempfile.TemporaryDirectory(prefix="core-live-") as temp, concurrent.futures.ThreadPoolExecutor(2) as pool:
        temp = Path(temp).resolve()
        runs = {program: pool.submit(session, temp / str(program), Path(built).resolve(), program) for program in names}
        for program, run in runs.items():
            sid, done, status, (row, agents), (owner, stored), sent, lines, made = run.result()
            print(f"{names[program]}: claude ended with {done.returncode} and said {done.stdout.strip()[:80]!r}; "
                  f"the core: {status}; the command ran: {made}")
            for line in lines:
                print(f"  {line['event']['hook_event_name']:17}{line['event'].get('tool_name', ''):7}"
                      f"{'subagent ' if line['event'].get('agent_id') else ''}{shown(line)}"
                      + (f"; FAILED {line['failed']}" if "failed" in line else ""))
            def count(events):
                return collections.Counter((event["hook_event_name"], event.get("tool_name"), event.get("agent_id")) for event in events)
            told, logged = count(sent), count(line["event"] for line in lines)
            missing, more = told - logged, logged - told
            bad = [line for line in lines if "failed" in line]
            print(f"  {len(sent)} events sent by Claude, {len(lines)} lines, {sum(missing.values())} missing, {sum(more.values())} too many, "
                  f"{len(bad)} failed; the tables are the {owner}'s, which has written {stored} of the lines")
            print(f"  at the end: {row[1]}: {row[2]!r}; subagents: {agents}")
            good = (done.returncode == 0 and made and status == "Running" and owner == "core" and row[:2] == (sid, "Review")
                    and row[2].strip() in done.stdout and agents and {state for _, state in agents} == {"Finished"}
                    and not (missing or more or bad) and stored == len(lines) > 5)
            wrong += not good
            if not good:
                print("  WRONG", dict(missing), dict(more), done.stderr[-500:].replace(str(temp), "…"))
    print(f"{wrong} wrong")
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
