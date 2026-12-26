#!/usr/bin/env python3
"""What a Claude hook leaves when it is killed: with the version before the core took over, and with this checkout.

Usage: killed_hook.py [OLD]    (OLD: a commit, or a folder with that version's Sources; default 5ecbd5b)

Claude kills a hook that it cancels. For seven events the hook is killed at each place where it has just written
something, and while it builds the agent's context: the old version after each of its commits, this one after each request
that the core has answered, which "0" says for the moment before Python handles the event. This one runs with a core, as
the built `meridian hook` and as `streams.py hook`, which sessions from before the core have. Then a tool call follows, and the probe says what the event has left in the log and in the
terminal's rows, and whether the call finds rows that no line of the log shows: `replay` calls that unrecorded.

Everything happens in temporary homes. Exits with 1 when this checkout leaves an event without exactly one line, or a
change that the log does not show.
"""
import concurrent.futures
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
EVENTS = dict(UserPromptSubmit=dict(prompt="Go on."), Stop=dict(last_assistant_message="Done."),
              StopFailure=dict(error_details="Overloaded."), SessionStart=dict(source="compact"),
              PostToolUse=dict(tool_name="Bash", tool_input={}), SubagentStop=dict(agent_id="a"),
              Notification=dict(message="Permission?"))
# Runs the hook of the Sources in sys.argv[1]. `KILL` is the number of writes after which it kills itself, or "context".
DRIVER = r'''
import json, os, signal, sqlite3, sys
sys.dont_write_bytecode = True
sys.path.insert(0, os.environ["SOURCES"])
import streams
stop, done = os.environ.get("KILL"), 0
def die():
    os.kill(os.getpid(), signal.SIGKILL)
def wrote():
    global done
    done += 1
    if str(done) == stop:
        die()
class Watched(sqlite3.Connection):
    def __exit__(self, *error):
        changed, result = self.in_transaction, super().__exit__(*error)
        if changed:
            wrote()
        return result
    def commit(self):
        changed = self.in_transaction
        super().commit()
        if changed:
            wrote()
issue = dict(id="mx-example", title="Example", status="open", metadata=dict(folder="/nonexistent", provider="claude"))
streams.bd = lambda *args, **options: json.dumps([issue]) if options.get("capture", True) else ""
streams.checkpoints.show = lambda *args, **options: issue
streams.agent_context = lambda *args: die() if stop == "context" else ""
if os.environ["WATCH"] == "commits":
    connect = sqlite3.connect
    sqlite3.connect = lambda *args, **options: connect(*args, **dict(options, factory=Watched))
else:
    import core_client
    ask = core_client.ask
    def counted(*args):
        answer = ask(*args)
        wrote()
        return answer
    core_client.ask = counted
    if stop == "0":
        streams._hook = lambda *args: die()
streams.main(*sys.argv[1:])
with open(os.environ["HOME"] + "/ended", "w"):
    pass
'''


class Home:
    def __init__(self, folder, sources, program=None, old_command=True):
        """program: the core's. old_command: the hook runs as `streams.py hook`, and not as the program."""
        self.folder, self.sources, self.program = Path(tempfile.mkdtemp(dir=folder)), sources, None if old_command else program
        self.state = self.folder / "state"
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.folder), MERIDIAN_HOME=str(self.state), SOURCES=str(sources),
                        WATCH="requests" if program else "commits", PYTHONDONTWRITEBYTECODE="1")
        subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import streams; streams.database().close()",
                        str(sources)], env=self.env, check=True)
        with contextlib.closing(sqlite3.connect(self.state / "activity.sqlite")) as db, db:
            db.execute("INSERT INTO workstream_terminals (id,stream,provider,title) VALUES ('t-1','mx-example','claude','Claude')")
            db.execute("INSERT INTO activity (id,session,state,detail) VALUES ('t-1','sid','Working','Busy.')")
            db.execute("INSERT INTO manager_tools VALUES ('t-1','sid','Reading a.md',0)")
        self.core = None
        if program:
            self.core = subprocess.Popen([program, "serve"], env=self.env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
            while subprocess.run([program, "status"], env=self.env, capture_output=True).stdout != b"Running\n":
                time.sleep(0.01)

    def hook(self, name, kill=None, **event):
        """Whether the hook ran to its end."""
        (self.folder / "ended").unlink(missing_ok=True)
        command = [self.program] if self.program else [sys.executable, str(self.folder.parent / "driver/Resources/streams.py")]
        subprocess.run([*command, "hook", "t-1", "sid"], env=dict(self.env, **{"KILL": kill} if kill else {}), capture_output=True, timeout=60,
                       input=json.dumps(dict(event, session_id="sid", hook_event_name=name)).encode())
        return (self.folder / "ended").exists()

    def rows(self):
        with contextlib.closing(sqlite3.connect(self.state / "activity.sqlite")) as db:
            return db.execute("SELECT state,detail FROM activity").fetchone(), db.execute("SELECT phrase FROM manager_tools").fetchone()

    def end(self):
        """All lines of the log, once the core has ended."""
        if self.core:
            time.sleep(1.2)  # It looks for hooks that are gone once a second.
            self.core.communicate(timeout=30)
        return [json.loads(line) for path in sorted((self.state / "events").glob("*.jsonl")) for line in path.read_text().splitlines()]


def killed(folder, sources, program, old_command, name, kill):
    """What a hook that is killed there leaves, or None when it does not come to that place."""
    home = Home(folder, sources, program, old_command)
    before = home.rows()
    ended = home.hook(name, kill, **EVENTS[name])
    after = home.rows()
    if program:
        time.sleep(1.2)
    home.hook("PreToolUse", tool_name="Read", tool_input=dict(file_path="b.md"))
    lines = home.end()
    if ended or not old_command and name in ("SubagentStop", "Notification"):
        return None  # Of these the hook ends with the core's answer, and there is no Python to kill.
    mine = [line for line in lines if line["event"].get("hook_event_name") == name]
    shown = mine[-1]["after"] if mine else dict(activity=["sid", *before[0]], tool=before[1] and ["sid", *before[1]])
    found = lines[-1]["before"]
    unrecorded = [part for part in ("activity", "tool") if (shown[part] or [0, 0, 0, 0])[1:3] != (found[part] or [0, 0, 0, 0])[1:3]]
    changed = [part for part, old, new in zip(("the state", "the tool"), before, after) if old != new]
    return len(mine), unrecorded, f"{len(mine)} lines in the log; changed: {' and '.join(changed) or 'nothing':22}; " \
        f"the terminal shows {after[0][0]!r}, {'no tool' if after[1] is None else 'the old tool'}; " \
        f"{'the next event finds an unrecorded ' + ' and '.join(unrecorded) if unrecorded else 'the log explains the rows'}"


def main(old="5ecbd5b"):
    cargo = shutil.which("cargo") or str(Path.home() / ".cargo/bin/cargo")
    subprocess.run([cargo, "build", "-q", "--locked", "-j", "2", "-p", "meridian-cli"], cwd=ROOT / "core", check=True)
    wrong = 0
    with tempfile.TemporaryDirectory(prefix="killed-") as folder:
        folder = Path(folder).resolve()
        for name in ("driver/Resources", "driver/Helpers", "old"):
            (folder / name).mkdir(parents=True)
        (folder / "driver/Resources/streams.py").write_text(DRIVER)
        target = Path(os.environ.get("CARGO_TARGET_DIR") or ROOT / "core/target")
        shutil.copy2(target / "debug/meridian", folder / "driver/Helpers/meridian")
        if Path(old).is_dir():
            old = Path(old).resolve()
        else:
            archive = subprocess.run(["git", "archive", old, "Sources"], cwd=ROOT, check=True, capture_output=True).stdout
            tarfile.open(fileobj=io.BytesIO(archive)).extractall(folder / "old")
            old = folder / "old/Sources"
        program = str(folder / "driver/Helpers/meridian")
        versions = {"before the core": (old, None, True), "meridian hook": (ROOT / "Sources", program, False),
                    "streams.py hook": (ROOT / "Sources", program, True)}
        places = [str(number) for number in range(9)] + ["context"]
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            runs = {(version, name, kill): pool.submit(killed, folder, *how, name, kill) for version, how in versions.items()
                    for name in EVENTS for kill in places if how[1] or kill != "0"}
            for name in EVENTS:
                print(name)
                for version in versions:
                    for kill in places:
                        run = runs.get((version, name, kill))
                        if run is None or (found := run.result()) is None:
                            continue
                        lines, unrecorded, text = found
                        wrong += versions[version][1] is not None and (lines != 1 or bool(unrecorded))
                        where = "in the context" if kill == "context" else f"after write {kill}"
                        print(f"  {version:15} killed {where:14}: {text}")
    print(f"{wrong} wrong with this checkout")
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
