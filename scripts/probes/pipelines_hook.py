#!/usr/bin/env python3
"""Time whole Claude hooks with the pipelines in Python and in Rust, count their calls, and kill them.

Usage: pipelines_hook.py [CALLS]    (default 15 of each kind)
Lays both versions out as the app has them, with the release program, in a temporary home of each. The two take turns on
the same event, so that a busy moment of the Mac meets both, and must leave the same run. Then the new hook, as `meridian
hook` with a core of its own, is killed just before, during and after its call; the probe says how often the event is in
the log and in the run. Exits with 1 when an event is recorded twice, or a hook makes more than one call.
"""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
BEFORE = "3654dc40740c9dca920d9baf22dcf577afe3b80e"  # The last commit with the pipelines in Python.
SETUP = """import sys; sys.path.insert(0, sys.argv[1]); import streams
with streams.database() as db:
    for key in ("plain", "run"):
        db.execute("INSERT INTO workstream_terminals VALUES (?,?,'claude','T')", (key, key))
        db.execute("INSERT INTO activity VALUES (?,'sid','Working','',NULL)", (key,))"""
# Ends the hook around the call, or counts the call.
SHIM = """#!/bin/sh
real="$(dirname "$0")/real"
[ "$1 $2" = "call pipelines" ] || exec "$real" "$@"
exec 3<&0
case "$KILL" in
before) kill -9 $PPID;;
during) "$real" "$@" <&3 & kill -9 $PPID; wait;;
after) "$real" "$@"; kill -9 $PPID;;
*) echo "$2 $3" >> "$MERIDIAN_HOME/calls"; exec "$real" "$@";;
esac
"""


def tool(name, response="", **arguments):
    return dict(session_id="sid", hook_event_name="PostToolUse", tool_name=name, tool_input=arguments, tool_response=response)


START = tool("Skill", skill="superpowers:executing-plans")
CREATE = tool("Bash", dict(stdout="https://github.com/o/r/pull/12"), command="gh pr create")
KINDS = {"a command, no run": ("plain", tool("Bash", command="make test")), "gh pr create, no run": ("plain", CREATE),
         "a command in a run": ("run", tool("Bash", command="make test")), "a skill in a run": ("run", tool("Skill", skill="superpowers:brainstorming")),
         "gh pr create in a run": ("run", CREATE)}


def load():
    return "load " + " ".join(f"{value:.1f}" for value in os.getloadavg()) + f" on {os.cpu_count()} CPU cores"


def at(values, share):
    return sorted(values)[min(int(len(values) * share), len(values) - 1)]


class Version:
    def __init__(self, temp, name):
        self.home, resources, helpers = temp / name / "home", temp / name / "Resources", temp / name / "Helpers"
        self.home.mkdir(parents=True, mode=0o700)
        helpers.mkdir()
        self.program, self.bridge = helpers / "meridian", resources / "streams.py"
        if name == "Python":
            archive = subprocess.run(["git", "archive", BEFORE, "Sources"], cwd=ROOT, capture_output=True, check=True)
            resources.mkdir()
            subprocess.run(["tar", "-x", "--strip-components", "1", "-C", resources], input=archive.stdout, check=True)
        else:
            shutil.copytree(ROOT / "Sources", resources, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy2(ROOT / "core/target/release/meridian", self.program)
        self.env = dict(PATH="/usr/bin:/bin", HOME=str(temp), MERIDIAN_HOME=str(self.home), CLAUDE_PROJECT_DIR=str(temp))
        subprocess.run(["/usr/bin/python3", "-c", SETUP, resources], env=self.env, check=True)
        self.hook("run", START)

    def hook(self, key, event, kill="", program=("/usr/bin/python3",)):
        """Milliseconds until its end, and its status."""
        started = time.perf_counter()
        command = [*program, *([] if kill else [str(self.bridge)]), "hook", key, "sid"]
        done = subprocess.run(command, input=json.dumps(event), text=True,
                              env=dict(self.env, KILL=kill), capture_output=True)
        if done.returncode and not kill:
            sys.exit(done.stderr)
        return (time.perf_counter() - started) * 1000, done.returncode

    def runs(self):
        """The runs, with 0 for each time."""
        with sqlite3.connect(self.home / "activity.sqlite") as db:
            rows = db.execute("SELECT stream,run FROM pipeline_runs ORDER BY stream").fetchall()
        return [(stream, json.loads(run, parse_float=lambda _: 0)) for stream, run in rows]

    def forget(self):
        with sqlite3.connect(self.home / "activity.sqlite", timeout=10) as db:
            db.execute("DELETE FROM pipeline_runs")
        self.hook("run", START)

    def logged(self):
        return sum(len(path.read_text().splitlines()) for path in (self.home / "events").glob("*.jsonl"))


def main(calls):
    cargo = shutil.which("cargo") or str(Path.home() / ".cargo/bin/cargo")
    subprocess.run([cargo, "build", "-q", "--locked", "--release", "-j", "2", "-p", "meridian-cli", "--bin", "meridian"],
                   cwd=ROOT / "core", check=True, env={k: v for k, v in os.environ.items() if k != "CARGO_TARGET_DIR"})
    wrong = 0
    with tempfile.TemporaryDirectory() as folder:
        versions = [Version(Path(folder).resolve(), name) for name in ("Python", "Rust")]
        print(load())
        times = {kind: ([], []) for kind in KINDS}
        for number in range(calls):
            for kind, (key, event) in KINDS.items():
                for which in (number % 2, 1 - number % 2):
                    times[kind][which].append(versions[which].hook(key, event)[0])
            old, new = (version.runs() for version in versions)
            wrong += old != new
        for kind, both in times.items():
            shown = "  ".join(f"{name} p50 {at(values, .5):6.1f} p95 {at(values, .95):6.1f}" for name, values in zip(("Python", "Rust"), both))
            print(f"{kind:22} {shown}  median of pairs {at([b - a for a, b in zip(*both)], .5):+6.1f} ms, {calls} calls each")
        print(load())
        print(f"runs that differ after a round of events: {wrong} of {calls}")

        new = versions[1]
        new.program.rename(new.program.with_name("real"))
        new.program.write_text(SHIM)
        new.program.chmod(0o755)
        for kind, (key, event) in KINDS.items():
            (new.home / "calls").write_text("")
            new.hook(key, event)
            made = (new.home / "calls").read_text().splitlines()
            wrong += len(made) > 1
            print(f"{kind:22} calls of meridian: {made}")
        for name in ("SessionStart", "UserPromptSubmit", "PreToolUse", "PermissionRequest", "PostToolUseFailure", "SubagentStop", "Stop"):
            (new.home / "calls").write_text("")
            new.hook("run", dict(CREATE, hook_event_name=name, prompt="Go on.", last_assistant_message="Done.",
                                 **dict(agent_id="a", agent_type="Explore") if name == "SubagentStop" else {}))
            made = (new.home / "calls").read_text().splitlines()
            wrong += bool(made)
            print(f"{name:22} calls of meridian: {made}")
        new.forget()
        untouched = new.runs()
        new.hook("run", CREATE)
        once = new.runs()
        with sqlite3.connect(new.home / "activity.sqlite") as db:  # Each time that a run is stored.
            db.executescript("""CREATE TABLE stored (stream TEXT);
                CREATE TRIGGER stores AFTER INSERT ON pipeline_runs BEGIN INSERT INTO stored VALUES (NEW.stream); END""")
        for moment, expected in (("before", untouched), ("during", once), ("after", once)):
            new.forget()
            with sqlite3.connect(new.home / "activity.sqlite") as db:
                db.execute("DELETE FROM stored")
            real, lines = new.program.with_name("real"), new.logged()
            core = subprocess.Popen([real, "serve"], env=new.env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
            while subprocess.run([real, "status"], env=new.env, capture_output=True).stdout != b"Running\n":
                time.sleep(.01)
            status = new.hook("run", CREATE, moment, [real])[1]
            time.sleep(1.5)  # The call goes on without the hook, and the core looks for hooks that are gone.
            core.communicate(timeout=30)
            left, lines = new.runs(), new.logged() - lines
            with sqlite3.connect(new.home / "activity.sqlite") as db:
                stored = db.execute("SELECT count(*) FROM stored").fetchone()[0]
            fine = status != 0 and left == expected and lines == 1 and stored == (moment != "before")
            wrong += not fine
            print(f"killed {moment:6} its call: {lines} line in the log, the run stored {stored} times, the pull request is in it "
                  f"{'once' if left == once else 'not at all' if left == untouched else 'in another way'}{'' if fine else ' WRONG'}")
    print(f"{wrong} wrong")
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 15))
