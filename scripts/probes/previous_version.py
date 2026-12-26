#!/usr/bin/env python3
"""Whether the previous version's code still works on a database that the core owns.

Usage: previous_version.py [--seconds N] [--data ACTIVITY_SQLITE] [--commit 5ecbd5b] [--meridian BINARY]

Observers that the previous version started keep its code in memory and write until their terminal ends. An error from
SQLite ends the agent they watch. This takes that version's real code from git and, in a temporary home:

1. gives the database to `meridian serve`, which adds its tables;
2. runs that version's Codex observer, writes as its Antigravity watcher does, and runs its hooks, while four clients
   send the core commands and events for the same and other terminals;
3. checks that nobody had an error, and that the last state each one wrote is there.

--data does the same on a private copy of a real database. The core's tables may change no row and no definition of the
others, and that version's sidebar must show every terminal as it did before the core. Reported are only numbers.
"""
import argparse
from contextlib import closing
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
OBSERVER = r'''
import json, sys, time
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import activity_schema, agy_session, codex_session, event_log, streams
kind, end = sys.argv[2], time.time() + float(sys.argv[3])
assert activity_schema.LATEST == 3
rounds = 0
if kind == "codex":
    class Client:
        """Codex, which works, asks and finishes in turn, with a subagent."""
        def call(self, method, params):
            if method == "thread/loaded/list":
                return dict(data=["thread", "child"] if rounds % 3 else ["thread"], nextCursor=None)
            if method == "thread/read":
                child = params["threadId"] == "child"
                status = [dict(type="active", activeFlags=[]), dict(type="active", activeFlags=["waitingOnApproval"]), dict(type="idle")]
                return dict(thread=dict(status=status[rounds % 3], parentThreadId="thread" if child else None, path=None, cwd="/",
                                        agentNickname="Child"))
            failed = rounds % 2
            turn = dict(id=str(rounds), status="failed" if failed else "completed", error=dict(message="Overloaded.") if failed else None,
                        items=[] if failed else [dict(type="agentMessage", text=f"Round {rounds}.")])
            return dict(data=[turn])
    db, previous, cache = streams.database(), None, {"started": time.time()}
    while time.time() < end:  # As codex_session.run does, without its pause.
        previous = codex_session.observe(Client(), db, "old-codex", previous, cache, bridge=streams)
        rounds += 1
elif kind == "agy":
    while time.time() < end:
        db = streams.database()  # Opened anew, as by every hook: its migrate meets the core's version.
        with event_log.change(streams, "agy", "old-agy", db=db):
            db.execute("UPDATE agy_terminals SET folder=? WHERE id='old-agy'", ("/nowhere",))
            agy_session.show(db, "old-agy", "Working", f"Round {rounds}.")
            shown = db.execute("SELECT detail FROM activity WHERE id='old-agy'").fetchone()[0]
        db.close()
        assert shown == agy_session.TRUST, shown
        rounds += 1
print(json.dumps(dict(rounds=rounds)))
'''

# What that version's sidebar shows of every terminal, with a made-up issue for each workstream instead of Beads.
READER = r'''
import json, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import streams
with streams.database() as db:
    keys = [key for key, in db.execute("SELECT DISTINCT stream FROM workstream_terminals ORDER BY stream")]
streams.beads.issues = lambda bridge: [dict(id=key, title=key, status="open", metadata=dict(folder=sys.argv[2])) for key in keys]
streams.TERMINALS, streams.legacy_sessions = Path(sys.argv[2]) / "sockets", set
streams.links.backfill = lambda *_: None  # It reads transcripts for links, which are not the core's.
shown = {terminal["id"]: terminal for row in streams.streams() for terminal in row["terminals"]}
print(json.dumps(shown, sort_keys=True))
'''


class Core:
    def __init__(self, home, binary, environment):
        self.path = str(home / "core.sock")
        self.process = subprocess.Popen([binary, "serve"], env=environment, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        end = time.time() + 60
        while time.time() < end:
            if self.process.poll() is not None:
                sys.exit("The core ended: " + self.process.stderr.read())
            with closing(socket.socket(socket.AF_UNIX)) as probe:
                if probe.connect_ex(self.path) == 0:
                    return
            time.sleep(.05)
        sys.exit("The core does not answer.")

    def ask(self, request):
        with closing(socket.socket(socket.AF_UNIX)) as client:
            client.settimeout(60)
            client.connect(self.path)
            client.sendall(b'{"hello":1}\n' + json.dumps(request).encode() + b"\n")
            with client.makefile() as lines:
                hello, answer = json.loads(lines.readline()), json.loads(lines.readline())
        if hello == {"hello": 1} and answer == {"python": True, "kept": True} and "hook" in request:
            return None  # It has stored the event with its state; only what Python adds is missing.
        if hello != {"hello": 1} or "done" not in answer:
            raise RuntimeError(f"The core answered {answer} to {request.get('command', 'an event')}.")
        return answer["done"]


def tables(db):
    """A digest of every table's rows and definition, but the core's own."""
    found = {}
    for kind, name, sql in db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall():
        if name == "activity_owner" or name.startswith(("core_", "sqlite_")):
            continue
        rows = sorted(map(repr, db.execute(f'SELECT * FROM "{name}"'))) if kind == "table" else []
        found[name] = hashlib.sha256(repr((sql, rows)).encode()).hexdigest(), len(rows)
    return found


def client(core, number, end, errors, counts):
    """What the core is told meanwhile: about a terminal of its own, and about the observers'."""
    key, count = f"new-{number}", 0
    try:
        core.ask(dict(command="register", args=dict(key=key, stream=key, provider="claude", title="Claude")))
        core.ask(dict(command="open_terminal", args=dict(key=key, detail="Claude is ready for a prompt.", session="s", transcript=None,
                                                         keep=False)))
        while time.time() < end:
            count += 1
            event = dict(hook_event_name="StopFailure", error_details=f"Round {count}.")
            line = dict(version=1, time=time.time(), provider="claude", terminal=key, session="s", event=event)
            core.ask(dict(id=f"{number}-{count}", hook=line))
            for terminal in ("old-codex", "old-agy", key):
                core.ask(dict(command="agy_folder", args=dict(key=terminal, folder="/nowhere")))
                core.ask(dict(command="close_terminal", args=dict(key=terminal)))
                core.ask(dict(command="reopen_terminal", args=dict(key=terminal)))
    except Exception as error:
        errors.append(f"client {number}: {type(error).__name__}: {error}")
    counts.append((key, count))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--commit", default="5ecbd5b")
    parser.add_argument("--meridian", type=Path, default=ROOT / "core/target/debug/meridian")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as folder:
        folder = Path(folder).resolve()
        run(options, folder)


def run(options, folder):
    old, home = folder / "old", folder / "home"
    archive = subprocess.run(["git", "archive", options.commit, "Sources"], cwd=ROOT, check=True, stdout=subprocess.PIPE).stdout
    tarfile.open(fileobj=io.BytesIO(archive)).extractall(old)
    home.mkdir(mode=0o700)
    environment = dict(HOME=str(home), MERIDIAN_HOME=str(home), PATH="/usr/bin:/bin", TMPDIR=str(folder), MERIDIAN_EVENT_LOG="1")
    path = home / "activity.sqlite"
    if options.data:
        with closing(sqlite3.connect(options.data.resolve().as_uri() + "?mode=ro", uri=True)) as source, closing(sqlite3.connect(path)) as copy:
            source.backup(copy)
        path.chmod(0o600)

    def python(source, *args, stdin=None):
        return subprocess.Popen(["/usr/bin/python3", *(["-c", source] if source else []), *map(str, args)], env=environment, text=True,
                                stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=home)

    def finish(process, what, text=None):
        out, error = process.communicate(text, timeout=options.seconds + 120)
        if process.returncode or "Error" in error:
            sys.exit(f"{what} failed with {process.returncode}:\n{error[-3000:]}")
        return out

    # The old version makes the database, or opens the copy. Then come its terminals, which its observers watch.
    opened = "import sys; sys.dont_write_bytecode = True; sys.path.insert(0, sys.argv[1]); import streams; streams.database().close()"
    finish(python(opened, old / "Sources"), "Opening")
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        for key, provider in (("old-codex", "codex"), ("old-agy", "agy"), ("old-claude", "claude")):
            db.execute("INSERT INTO workstream_terminals VALUES (?,?,?,?)", (key, key, provider, "Old"))
            db.execute("INSERT INTO activity VALUES (?,?,'Ready','Ready.',NULL)", (key, "s" if provider == "claude" else None))
        db.execute("INSERT INTO agy_terminals (id,launch,turns) VALUES ('old-agy','launch',0)")
    def sidebar():
        shown = json.loads(finish(python(READER, old / "Sources", home), "The sidebar"))
        return {key: terminal for key, terminal in shown.items() if not key.startswith(("old-", "new-"))}

    showed = sidebar()
    with closing(sqlite3.connect(path)) as db:
        before = tables(db)
    (home / "activity-owner").write_text("core\n")
    core = Core(home, options.meridian, environment)
    try:
        with closing(sqlite3.connect(path)) as db:
            version, = db.execute("PRAGMA user_version").fetchone()
            if version != 4 or tables(db) != before:
                sys.exit("Taking the tables over changed something else.")
        print(f"The core added its tables (version {version}); {len(before)} other definitions and "
              f"{sum(rows for _, rows in before.values())} rows are as they were.")
        end, errors, counts = time.time() + options.seconds, [], []
        clients = [threading.Thread(target=client, args=(core, number, end, errors, counts)) for number in range(4)]
        for thread in clients:
            thread.start()
        observers = {kind: python(OBSERVER, old / "Sources", kind, options.seconds) for kind in ("codex", "agy")}
        hooks = 0
        while time.time() < end:  # A session of the old version starts its own process for every event.
            hooks += 1
            event = dict(hook_event_name="StopFailure", session_id="s", error_details=f"Hook {hooks}.")
            hook = python(None, old / "Sources/streams.py", "hook", "old-claude", "s", stdin=subprocess.PIPE)
            finish(hook, "A hook", json.dumps(event))
        rounds = {kind: json.loads(finish(process, f"The {kind} observer"))["rounds"] for kind, process in observers.items()}
        for thread in clients:
            thread.join()
        if errors or core.process.poll() is not None:
            sys.exit("\n".join(errors) or "The core ended.")
        with closing(sqlite3.connect(path)) as db:
            shown = dict(db.execute("SELECT id,detail FROM activity"))
            parked, = db.execute("SELECT parked FROM agy_terminals WHERE id='old-agy'").fetchone()
            whole = db.execute("PRAGMA integrity_check").fetchone()[0]
        expected = {key: f"Round {count}." for key, count in counts}
        expected["old-claude"] = f"Hook {hooks}."
        # The observer's last answer from its made-up Codex, by the round it was in.
        last = rounds["codex"] - 1
        expected["old-codex"] = {0: "Codex is working on your request.", 1: "Codex is waiting for approval.",
                                 2: "Overloaded." if last % 2 else f"Round {last}."}[last % 3]
        wrong = [f"{key} shows {shown.get(key)!r} and not {detail!r}" for key, detail in expected.items() if shown.get(key) != detail]
        if wrong or json.loads(parked)[1] != f"Round {rounds['agy'] - 1}." or whole != "ok":
            sys.exit(f"The last state is not there: {wrong}, {whole}")
        print(f"No error in {options.seconds:g} s: the old version's observers wrote {rounds['codex']} (Codex) and {rounds['agy']} "
              f"(Antigravity) times and {hooks} hooks once each, while the core applied {sum(count for _, count in counts)} events "
              f"and {9 * sum(count for _, count in counts)} commands. Every last state is there.")
        if sidebar() != showed:
            sys.exit("The old version's sidebar shows another state now.")
        print(f"The old version's sidebar shows {len(showed)} other terminals as before.")
    finally:
        core.process.terminate()
        core.process.wait()


if __name__ == "__main__":
    main()
