#!/usr/bin/env python3
"""Presses the button in a copied app's settings that gives agent activity back to Python, and the one that lets the core
take it again, while agents' hooks write all the time. No event may be lost or applied twice. About a minute.

Usage: switch_app.py BUILD_APP     (build.sh's Meridian.app)

The copy has its own bundle ID, HOME and data folder, shows no window and asks for no notifications. Its bridge runs only
what reads, the hooks and the settings' own actions. Six made-up Claude terminals run hooks one event after another: three
the copy's hook program, as `streams.settings` has Claude do it, and three `streams.py hook`, as sessions do that were
started before the core. In each round the owner sends a prompt, Claude reads a file, a subagent starts and finishes, and
Claude asks for something. The prompt and the reading are the events that Python handles too.

After each of them the terminal's row must be the event's before the next one is sent. Triggers in the copy's database
count every write of a terminal's state, its tool and its subagents, also one that changes nothing, once it is committed:
each event must have written its rows exactly once, and have one line in the event log, whoever wrote it. Two more
terminals have hooks that are killed after a random time, one with each program: their events may have written and
logged nothing or once. While Python owns the tables such a hook leaves a row without a line, as before.

First the copy is compared with the build and the commit, and the running programs with the copy. The steps, each with
the hooks running:

1. the app starts and the core takes the tables over;   2. the button: Python;   3. the button: the core;
4. the core is killed and the button gives the tables to Python, without a running core;   5. the button: the core;
6. the app quits while the core owns the tables, and hooks go on without one;   7. the app starts again;
8. the button: Python, and the app quits.
"""
import collections
import contextlib
import json
import os
from pathlib import Path
import random
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
TITLES = dict(python="Give agent activity back to Python", core="Let the core write agent activity")
WRAPPER = """import os, sys
if (sys.argv[1:] or ['-'])[0] not in ('watch', 'list', 'manager-state', 'bot-profiles', 'hook') and sys.argv[1:] not in (
        ['settings', 'state'], ['settings', 'activity-owner']):
    sys.exit('refused by the probe')
os.execv(sys.executable, [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'streams_real.py')] + sys.argv[1:])
"""


# What an event writes, as `written` tells it: the table, and what is unlike every other event's.
COUNTED = """
CREATE TABLE written (terminal TEXT, what TEXT, mark TEXT);
CREATE TRIGGER count_activity AFTER UPDATE ON activity BEGIN INSERT INTO written VALUES (NEW.id,'state',NEW.detail); END;
CREATE TRIGGER count_tool AFTER INSERT ON manager_tools BEGIN INSERT INTO written VALUES (NEW.terminal,'tool',NEW.phrase); END;
CREATE TRIGGER count_start AFTER INSERT ON agents BEGIN INSERT INTO written VALUES (NEW.stream,'subagent '||NEW.state,NEW.agent); END;
CREATE TRIGGER count_stop AFTER UPDATE ON agents BEGIN INSERT INTO written VALUES (NEW.stream,'subagent '||NEW.state,NEW.agent); END;
"""


def writes(name, event):
    """What `written` has once for this event."""
    return {"UserPromptSubmit": ("state", "Claude is working on your request."), "PostToolUse": ("state", "Claude is continuing."),
            "PreToolUse": ("tool", "Reading " + mark(event)), "Notification": ("state", mark(event)),
            "SubagentStart": ("subagent Working", mark(event)), "SubagentStop": ("subagent Finished", mark(event))}[name]


def compared(build, copy, temp):
    """Whether the copy is the build, and the build this commit. Only what the probe changes may differ."""
    def text(*command):
        return subprocess.run(command, cwd=HERE, check=True, capture_output=True, text=True).stdout.strip()

    def files(app):
        return {str(path.relative_to(app)) for path in app.rglob("*") if path.is_file() and not path.is_symlink()}

    def unsigned(path):
        bare = temp / "bare"
        shutil.copy2(path, bare)
        subprocess.run(["codesign", "--remove-signature", bare], check=True, capture_output=True)
        return bare.read_bytes()
    changed = {"Contents/Info.plist", "Contents/Resources/streams.py", "Contents/Resources/streams_real.py"}
    names = {name for name in files(build) | files(copy) if "_CodeSignature" not in name}
    other = sorted(name for name in names if not (build / name).exists() or not (copy / name).exists()
                   or (build / name).read_bytes() != (copy / name).read_bytes())
    binary = "Contents/MacOS/Meridian"  # Signing the copy writes the signature into it.
    same = unsigned(build / binary) == unsigned(copy / binary)
    real = (copy / "Contents/Resources/streams_real.py").read_bytes() == (build / "Contents/Resources/streams.py").read_bytes()
    top = Path(text("git", "rev-parse", "--show-toplevel"))
    sources = [path for path in (build / "Contents/Resources").glob("*.py")]
    unlike = [path.name for path in sources if path.read_bytes() != (top / "Sources" / path.name).read_bytes()]
    dirty = text("git", "status", "--porcelain")
    newest = max(path.stat().st_mtime for folder in ("Sources", "core/crates") for path in (top / folder).rglob("*") if path.is_file())
    built = min((build / name).stat().st_mtime for name in (binary, "Contents/Helpers/meridian"))
    print(f"commit {text('git', 'rev-parse', 'HEAD')}, {'with changes: ' + dirty if dirty else 'nothing changed since'}; "
          f"{len(sources)} modules of the build, {len(unlike)} unlike the commit's; "
          f"programs built {'after' if built > newest else 'BEFORE'} the last change of a source")
    print(f"{len(names)} files in the copy, other than the build's: {', '.join(other)}; "
          f"{binary} without its signature: {'the same' if same else 'ANOTHER'}; "
          f"streams_real.py is the build's streams.py: {real}")
    return set(other) <= changed | {binary} and same and real and not unlike and not dirty and built > newest


def wait(condition, seconds):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.05)
    return bool(condition())


def mark(event):
    """What tells an event of the probe from the terminal's others of that name, as far as the log keeps it."""
    return event.get("agent_id") or event.get("message") or Path((event.get("tool_input") or {}).get("file_path", "")).name


class Agent(threading.Thread):
    """A terminal whose hooks run one after the other."""
    def __init__(self, number, program, env, stop, path):
        super().__init__()
        self.key, self.program, self.env, self.stop, self.path = f"probe-{number}", program, env, stop, path
        self.finished, self.last, self.times, self.errors, self.missing, self.waited = [], None, [], [], [], 0
        self.sent, self.wrote = collections.Counter(), collections.Counter()

    def hook(self, name, **event):
        self.sent[self.key, name, mark(event)] += 1
        self.wrote[(self.key, *writes(name, event))] += 1
        started = time.monotonic()
        done = subprocess.run([*self.program, "hook", self.key, "s"], env=self.env, capture_output=True, text=True,
                              input=json.dumps(dict(event, hook_event_name=name, session_id="s")))
        self.times.append(time.monotonic() - started)
        if done.returncode or done.stderr:
            self.errors.append((name, done.returncode, done.stderr[-300:]))

    def row(self):
        activity = self.db.execute("SELECT state,detail FROM activity WHERE id=?", (self.key,)).fetchone()
        tool = self.db.execute("SELECT phrase FROM manager_tools WHERE terminal=?", (self.key,)).fetchone()
        return (*activity, tool[0] if tool else None)

    def shows(self, what, expected):
        """The event is in the terminal's rows, at once or, where it had to wait for a core, before anything else is sent."""
        if not expected(self.row()):
            self.waited += 1
            if not wait(lambda: expected(self.row()), 20):
                self.missing.append((what, self.row()))

    def run(self):
        self.db = sqlite3.connect(self.path, timeout=20)
        n = 0
        while not self.stop.is_set():
            n += 1
            agent = f"a{n}"
            self.hook("UserPromptSubmit", prompt=f"Question {n}")
            self.shows("prompt", lambda row: row[0] == "Working" and row[2] is None)
            self.hook("PreToolUse", tool_name="Read", tool_input=dict(file_path=f"/nowhere/{n}.md"))
            self.shows("tool", lambda row: row[0] == "Working" and f"{n}.md" in (row[2] or ""))
            self.hook("PostToolUse", tool_name="Read", tool_input=dict(file_path=f"/nowhere/{n}.md"), tool_response="x")
            self.shows("result", lambda row: row[0] == "Working")
            self.hook("SubagentStart", agent_id=agent, agent_type="Explore")
            self.hook("SubagentStop", agent_id=agent, agent_type="Explore", last_assistant_message=f"Result {n}")
            self.finished.append(agent)
            self.last = f"Message {n}"
            self.hook("Notification", message=self.last, notification_type="permission_prompt")
            self.shows("notification", lambda row: row[:2] == ("Needs you", self.last))


class Killed(Agent):
    """One whose hooks are killed, with everything they have started, after a time that Claude would not choose."""
    ended = 0

    def hook(self, name, **event):
        self.sent[self.key, name, mark(event)] += 1
        self.wrote[(self.key, *writes(name, event))] += 1
        process = subprocess.Popen([*self.program, "hook", self.key, "s"], env=self.env, stdin=subprocess.PIPE,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        process.stdin.write(json.dumps(dict(event, hook_event_name=name, session_id="s")).encode())
        process.stdin.close()
        try:
            process.wait(random.uniform(0.005, 0.35))
            self.ended += 1
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError, PermissionError):  # It ended just now, and what is left is no group.
                os.killpg(process.pid, signal.SIGKILL)
            process.kill()
            process.wait()

    def shows(self, what, expected):
        pass


def main(build):
    build = Path(build).resolve()
    temp = Path(tempfile.mkdtemp(prefix="msw.", dir="/tmp")).resolve()
    bundle, app, stop, agents, good = f"local.meridian.switch-probe-{os.getpid()}", None, threading.Event(), [], True
    killed = []
    try:
        copy, user, home = temp / "Meridian.app", temp / "user", temp / "home"
        subprocess.run(["cp", "-cR", build, copy], check=True)
        user.mkdir()
        home.mkdir(mode=0o700)
        (temp / "bin").mkdir()
        claude = temp / "bin/claude"
        claude.write_text("#!/bin/sh\n[ \"$*\" = 'auth status' ] && echo '{\"loggedIn\": true}' && exit\nexit 1\n")
        claude.chmod(0o755)
        resources = copy / "Contents/Resources"
        (resources / "streams.py").rename(resources / "streams_real.py")
        (resources / "streams.py").write_text(WRAPPER)
        subprocess.run(["/usr/libexec/PlistBuddy", "-c", f"Set CFBundleIdentifier {bundle}", copy / "Contents/Info.plist"], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", copy], check=True, capture_output=True)
        subprocess.run(["clang", "-fobjc-arc", "-dynamiclib", "-framework", "Cocoa", "-framework", "UserNotifications",
                        HERE / "WatchAppProbe.m", "-o", temp / "probe.dylib"], check=True)
        good = compared(build, copy, temp)
        env = dict(HOME=str(user), MERIDIAN_HOME=str(home), SHELL="/bin/sh", TMPDIR=os.environ.get("TMPDIR", "/tmp"),
                   USER=os.environ["USER"], PATH=f"{temp}/bin:/usr/bin:/bin")
        made = "import sys; sys.path.insert(0, sys.argv[1]); import streams_real; db = streams_real.database()\nwith db:\n" \
               "    for n in range(8):\n        key = f'probe-{n}'\n" \
               "        db.execute(\"INSERT INTO workstream_terminals VALUES (?,?,'claude','Claude')\", (key, key))\n" \
               "        db.execute(\"INSERT INTO activity VALUES (?,'s','Working','Busy.',NULL)\", (key,))\n"
        subprocess.run(["/usr/bin/python3", "-c", made, resources], env=dict(env, PYTHONDONTWRITEBYTECODE="1"), check=True)
        log = temp / "log"

        def launch():
            return subprocess.Popen([copy / "Contents/MacOS/Meridian", "-didMigrateBrandPreferences", "YES"], stdout=subprocess.DEVNULL,
                                    env=dict(env, DYLD_INSERT_LIBRARIES=str(temp / "probe.dylib"),
                                             PROBE_PRESS="|".join(TITLES.values())), stderr=log.open("a"))
        app = launch()
        db = sqlite3.connect(home / "activity.sqlite", timeout=10)
        db.executescript(COUNTED)

        def owner():
            with contextlib.suppress(sqlite3.OperationalError):
                return db.execute("SELECT owner FROM activity_owner").fetchone()[0]
            return "python"

        def core():
            return subprocess.run(["pgrep", "-P", str(app.pid), "-f", "meridian serve"], capture_output=True, text=True).stdout.strip()
        program = copy / "Contents/Helpers/meridian"
        commands = [program], ["/usr/bin/python3", resources / "streams.py"]
        agents = [Agent(number, commands[number % 2], env, stop, home / "activity.sqlite") for number in range(6)]
        killed = [Killed(number, commands[number % 2], env, stop, home / "activity.sqlite") for number in (6, 7)]
        for agent in agents + killed:
            agent.start()

        def step(text, reached, seconds=40):
            nonlocal good
            began, before = time.monotonic(), sum(len(agent.times) for agent in agents)
            done = wait(reached, seconds)
            good = good and done
            print(f"{'ok  ' if done else 'FAIL'} {text}: {time.monotonic() - began:.1f} s, "
                  f"{sum(len(agent.times) for agent in agents) - before} hooks meanwhile")
            time.sleep(4)

        def press(to):
            count = log.read_text().count("PRESSED yes " + TITLES[to])
            app.send_signal(signal.SIGUSR2)
            if not wait(lambda: log.read_text().count("PRESSED yes " + TITLES[to]) > count, 30):
                sys.exit("FAIL no button\n" + log.read_text()[-1500:])
        step("the app starts and the core takes the tables over", lambda: owner() == "core" and core())
        paths = [os.path.realpath(subprocess.run(["ps", "-o", "comm=", "-p", pid], capture_output=True, text=True).stdout.strip())
                 for pid in (str(app.pid), core())]
        ours = paths == [str(copy / "Contents/MacOS/Meridian"), str(program)]
        good = good and ours
        print(f"{'ok  ' if ours else 'FAIL'} the app and its core run from the copy", *([] if ours else paths))
        press("python")
        step("the button gives them back to Python", lambda: owner() == "python")
        press("core")
        step("the button lets the core take them", lambda: owner() == "core" and core())
        os.kill(int(core()), signal.SIGKILL)
        press("python")
        step("the core is killed and the button gives them back all the same", lambda: owner() == "python")
        press("core")
        step("the button lets the core take them", lambda: owner() == "core" and core())
        app.send_signal(signal.SIGUSR1)
        step("the app quits, and hooks go on without a core", lambda: app.poll() is not None, 15)
        good = good and owner() == "core"
        app = launch()
        step("the app starts again with its core", lambda: owner() == "core" and core())
        press("python")
        step("the button gives them back to Python", lambda: owner() == "python")
        app.send_signal(signal.SIGUSR1)
        step("the app quits while hooks write", lambda: app.poll() is not None, 15)
        stop.set()
        for agent in agents + killed:
            agent.join()
        subprocess.run([program, "serve"], env=env, stdin=subprocess.DEVNULL, capture_output=True)  # As the app tries each minute.
        time.sleep(3)  # Whatever still wants to write.
        spooled = [path.name for path in (home / "spool").glob("*")] if (home / "spool").exists() else []
        lost = again = wrong = 0
        for agent in agents:
            rows = dict((name, (state, result)) for name, state, result in
                        db.execute("SELECT agent,state,result FROM agents WHERE stream=?", (agent.key,)))
            lost += sum(name not in rows for name in agent.finished)
            again += sum(name in rows and rows[name] != ("Finished", "Result " + name[1:]) for name in agent.finished)
            shown = db.execute("SELECT state,detail FROM activity WHERE id=?", (agent.key,)).fetchone()
            wrong += shown != ("Needs you", agent.last)
        missing = [entry for agent in agents for entry in agent.missing]
        for kind, those in (("meridian hook", agents[::2]), ("streams.py hook", agents[1::2])):
            times = sorted(value for agent in those for value in agent.times)
            print(f"{kind}: {len(times)} hooks, {sum(len(agent.finished) for agent in those)} rounds; one took "
                  f"{times[len(times) // 2]:.2f} s, 95 % under {times[len(times) * 95 // 100]:.2f} s, at most {times[-1]:.2f} s")
            good = good and len(times) > 200
        errors = [error for agent in agents for error in agent.errors]
        print(f"{sum(len(agent.finished) for agent in agents)} subagents: {lost} lost, {again} not finished; "
              f"{sum(agent.waited for agent in agents)} events had to wait for their row, {len(missing)} never had it", *missing[:3])
        print(f"{wrong} terminals with another state than their last event; {len(spooled)} events left in the spool; "
              f"{len(errors)} hooks ended with an error; load {os.getloadavg()[0]:.0f}", *errors[:3])
        sent = sum((agent.sent for agent in agents), collections.Counter())
        written = collections.Counter(db.execute("SELECT terminal,what,mark FROM written").fetchall())
        whole = sum((agent.wrote for agent in agents), collections.Counter())
        mine = collections.Counter({what: count for what, count in written.items() if what in whole})
        print(f"{sum(whole.values())} writes expected, one for each event: {sum((whole - mine).values())} missing, "
              f"{sum((mine - whole).values())} too many", *list((whole - mine) + (mine - whole))[:3])
        good = good and mine == whole
        lines = [json.loads(line) for path in (home / "events").glob("*.jsonl") for line in path.open()]
        logged = collections.Counter((line["terminal"], line["event"].get("hook_event_name"), mark(line["event"]))
                                     for line in lines if line["provider"] == "claude")
        cut, all_logged = {agent.key for agent in killed}, logged
        logged = collections.Counter({what: count for what, count in all_logged.items() if what[0] not in cut})
        failed = sum("failed" in line for line in lines if line["terminal"] not in cut)
        for agent in killed:
            lined = collections.Counter({what: count for what, count in all_logged.items() if what[0] == agent.key})
            made = collections.Counter({what: count for what, count in written.items() if what in agent.wrote})
            twice = sum((lined - agent.sent).values()), sum((made - agent.wrote).values())
            print(f"killed after a random time, {Path(agent.program[-1]).name}: {sum(agent.sent.values())} hooks, {agent.ended} ended before; "
                  f"{sum(lined.values())} lines, {twice[0]} too many; {sum(made.values())} writes, {twice[1]} too many")
            good = good and not any(twice) and sum(agent.sent.values()) - agent.ended > 50
        print(f"{sum(sent.values())} events sent: {sum((sent - logged).values())} without their line in the event log, "
              f"{sum((logged - sent).values())} lines too many, {failed} that say a hook failed", *list((sent - logged) + (logged - sent))[:3])
        good = good and not (lost or again or wrong or missing or spooled or errors or failed) and sent == logged
        print("PASS" if good else "FAIL")
        return 0 if good else 1
    finally:
        stop.set()
        for agent in agents + killed:
            if agent.is_alive():
                agent.join()
        if app and app.poll() is None:
            children = subprocess.run(["pgrep", "-P", str(app.pid)], capture_output=True, text=True).stdout.split()
            app.kill()
            app.wait()
            for child in children:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(int(child), signal.SIGKILL)
        shutil.rmtree(temp, ignore_errors=True)
        subprocess.run(["defaults", "delete", bundle], capture_output=True)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
