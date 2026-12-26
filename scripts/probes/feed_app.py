#!/usr/bin/env python3
"""How soon the sidebar of a copied app shows what an agent's hook wrote, with a real amount of data; how long whole hooks
take; and what the app's processes use when nothing happens. Or, with --faults, that the sidebar stays right when they die.

Usage: feed_app.py BUILD_APP SCRATCH_HOME [--faults | --seen | --without-program | --broken-program |
                   --then OLDER_APP]
Each takes one to two minutes.
SCRATCH_HOME comes from scratch_home.py and scratch_activity.py --without-pipelines. Each run works on a clone of it, so
two versions that run in turn start from the same data.

The copy has its own bundle ID, HOME and data folder, shows no window and asks for no notifications. Its bridge refuses
every action of the app but those that read, the hooks and the owner's switch, because the rows point at real worktrees
and pull requests. The probe adds one workstream, "Feed probe", whose terminal is a socket of its own, and runs the
copy's `meridian hook` for it, as Claude would. One of its tasks waits for others, so the sidebar shows it also when it is idle. FeedAppProbe.m reads the workstream's row in the app every 5 ms.

"Written" is when another connection finds the new state in the database, looked for every millisecond.
--seen follows a failed turn, a subagent and a tool line, presses "Start terminal" and has the whole bridge fail for a while.
--without-program takes `meridian` out of the copy: the app then runs `watch` alone, and Python answers the hooks.
--broken-program puts one there that ends at once. In both the tables were given back to Python before. --then runs an older version's app on the data that this one leaves.
"""
import contextlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
REAL = Path.home() / "Library/Application Support/Meridian"
GUARD = """import os, sys, time
with open(os.environ['MERIDIAN_HOME'] + '/probe-calls', 'a') as calls:
    calls.write(f"{time.time():.3f} {(sys.argv[1:] or ['-'])[0]}\\n")
if os.path.exists(os.environ['MERIDIAN_HOME'] + '/probe-refuses'):
    sys.exit('Probe error: ' + sys.argv[1])
if sys.argv[1:2] == ['open']:  # What the app shows after an action is looked at, not the action.
    print(sys.argv[2])
    sys.exit()
if (sys.argv[1:] or ['-'])[0] not in ('watch', 'list', 'manager-state', 'bot-profiles', 'hook') and sys.argv[1:] not in (
        ['settings', 'state'], ['settings', 'activity-owner']):
    sys.exit('refused by the probe')
"""
TITLES = dict(python="Give agent activity back to Python", core="Let the core write agent activity")
SESSION = "feed-probe-session"
IDLE, ROUNDS = 40, 30


def cpu(pid):
    text = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    minutes, seconds = text.rsplit(":", 1)
    return int(minutes.split(":")[-1]) * 60 + float(seconds)


def children(pid, what="."):
    return [int(line) for line in subprocess.run(["pgrep", "-P", str(pid), "-f", what], capture_output=True, text=True).stdout.split()]


def wait(condition, seconds):
    end = time.monotonic() + seconds
    while not (found := condition()) and time.monotonic() < end:
        time.sleep(0.02)
    return found


def load():
    return " ".join(f"{value:.0f}" for value in os.getloadavg())


def show(what, values, limit=None):
    values = sorted(values)
    at = lambda part: values[min(len(values) - 1, int(len(values) * part))]
    verdict = "" if limit is None else f"  limit {limit} ms: {'met' if at(.95) < limit else 'MISSED'}"
    print(f"{what:58}{len(values):4}  p50 {at(.5):7.1f} ms  p95 {at(.95):7.1f} ms  max {values[-1]:7.1f} ms{verdict}", flush=True)


class Copy:
    def __init__(self, build, home, temp, program="its own", again=None):
        self.home, self.temp, self.lines, self.texts = temp / "home", temp, [], ""
        if not again:
            subprocess.run(["cp", "-cR", home, self.home], check=True, stderr=subprocess.DEVNULL)  # It leaves sockets out, and says so.
        self.app = temp / "Meridian.app"
        shutil.rmtree(self.app, ignore_errors=True)
        subprocess.run(["cp", "-R", build, self.app], check=True)
        self.bundle = f"local.meridian.feed-probe-{os.getpid()}"
        self.meridian, resources = self.app / "Contents/Helpers/meridian", self.app / "Contents/Resources"
        self.bridge = resources / "streams.py"
        self.bridge.write_text(GUARD + self.bridge.read_text())
        self.command = [self.meridian] if program == "its own" else ["/usr/bin/python3", self.bridge]
        if program != "its own":
            self.meridian.unlink()
        if program == "broken":
            self.meridian.write_text(f"#!/bin/sh\necho \"$1\" >> {temp}/starts\nexit 1\n")
            self.meridian.chmod(0o755)
            subprocess.run(["codesign", "--force", "--sign", "-", self.meridian], check=True, capture_output=True)
        subprocess.run(["/usr/libexec/PlistBuddy", "-c", f"Set CFBundleIdentifier {self.bundle}", self.app / "Contents/Info.plist"], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", self.app], check=True, capture_output=True)
        for name in ("WatchAppProbe", "FeedAppProbe"):
            subprocess.run(["clang", "-fobjc-arc", "-dynamiclib", "-framework", "Cocoa", "-framework", "UserNotifications",
                            HERE / f"{name}.m", "-o", temp / f"{name}.dylib"], check=True)
        for name in ("user", "bin", "work"):
            (temp / name).mkdir(exist_ok=bool(again))
        for name, text in dict(claude="[ \"$*\" = 'auth status' ] && echo '{\"loggedIn\": true}' && exit\nexit 1\n",
                               gh="[ \"$1 $2\" = 'pr view' ] && echo https://github.com/o/r/pull/8 && exit\nexit 1\n").items():
            (temp / "bin" / name).write_text("#!/bin/sh\n" + text)
            (temp / "bin" / name).chmod(0o755)
        self.env = dict(HOME=str(temp / "user"), MERIDIAN_HOME=str(self.home), SHELL="/bin/sh", TMPDIR=os.environ.get("TMPDIR", "/tmp"),
                        USER=os.environ["USER"], PATH=f"{temp}/bin:/usr/bin:/bin")
        if again:
            self.key, self.folder, self.socket = again.key, again.folder, again.socket
            self.listen()
        else:
            self.workstream(resources)
        if program != "its own":  # The owner had given the tables back to Python: without a core, nobody else writes them.
            (self.home / "activity-owner").write_text("python\n")
            subprocess.run([Path(build) / "Contents/Helpers/meridian", "serve"], env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=30)
        self.db = sqlite3.connect(self.home / "activity.sqlite", timeout=10, isolation_level=None)

    def workstream(self, resources):
        work = self.temp / "work"
        git = lambda *args: subprocess.run(["git", "-c", "user.name=Probe", "-c", "user.email=probe@example.invalid", *args], cwd=work,
                                           env=self.env, check=True, capture_output=True)
        git("init", "-q")
        (work / "a.md").write_text("a\n")
        git("add", ".")
        git("commit", "-qm", "a")
        bd = lambda *args: subprocess.run([self.app / "Contents/Helpers/bd", *args], cwd=self.home, check=True, capture_output=True, text=True,
                                          env=dict(self.env, HOME=str(self.home), BEADS_DIR=str(self.home / ".beads"))).stdout.strip()
        self.key = bd("create", "--silent", "--title", f"Feed probe {os.getpid()}", "--metadata",
                      json.dumps(dict(folder=str(work), provider="claude")))
        task = bd("create", "--silent", "--parent", self.key, "--title", "Waits", "--metadata", json.dumps(dict(waiting_on="other")))
        bd("update", task, "-s", "blocked")
        made = "import sys; sys.argv[1:] = ['hook', *sys.argv[1:]]; sys.path.insert(0, sys.argv[2]); import streams, meridian_paths\n" \
               "with streams.database() as db:\n" \
               "    db.execute(\"INSERT INTO workstream_terminals VALUES (?,?,'claude','Claude')\", (sys.argv[3], sys.argv[3]))\n" \
               "    db.execute(\"INSERT INTO activity VALUES (?,?,'Ready','',NULL)\", (sys.argv[3], sys.argv[4]))\n" \
               "    db.execute(\"INSERT OR REPLACE INTO manager_settings VALUES ('bot_paused:manager','1')\")\n" \
               "print(streams.TERMINALS)"
        done = subprocess.run(["/usr/bin/python3", "-c", made, resources, self.key, SESSION], env=self.env, capture_output=True, text=True)
        if done.returncode:
            sys.exit(done.stderr)
        folder = Path(done.stdout.strip())
        # Its name comes from the scratch home's path, so nobody else's terminals are there.
        folder.mkdir(mode=0o700, exist_ok=True)
        self.folder, self.socket = folder, folder / self.key
        self.listen()

    def listen(self):
        self.folder.mkdir(mode=0o700, exist_ok=True)
        self.daemon = socket.socket(socket.AF_UNIX)
        self.daemon.bind(str(self.socket))
        self.daemon.listen(64)
        threading.Thread(target=self.answer, daemon=True).start()

    def answer(self):
        with contextlib.suppress(OSError):
            while True:
                self.daemon.accept()[0].close()

    def launch(self):
        libraries = ":".join(str(self.temp / f"{name}.dylib") for name in ("WatchAppProbe", "FeedAppProbe"))
        self.lines = []
        self.process = subprocess.Popen([self.app / "Contents/MacOS/Meridian", "-didMigrateBrandPreferences", "YES"], text=True,
                                        env=dict(self.env, DYLD_INSERT_LIBRARIES=libraries, PROBE_ROW=f"Feed probe {os.getpid()}",
                                                 PROBE_TEXTS=self.texts, PROBE_PRESS="|".join(TITLES.values())), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        threading.Thread(target=self.read, args=(self.process,), daemon=True).start()

    def read(self, process):
        for line in process.stderr:
            self.lines.append(line.rstrip("\n"))

    def status(self):
        """(when, what) the sidebar's row said last."""
        for line in reversed(self.lines[:]):
            parts = line.split(" ", 2)
            if parts[0] == "ROW" and parts[1][0].isdigit():
                return float(parts[1]), parts[2].rsplit(" · ", 1)[-1]
        return 0.0, None

    def shown(self, status, after, seconds=20):
        """When the row said it, not before `after`."""
        return wait(lambda: (lambda at, now: now == status and at >= after and at)(*self.status()), seconds)

    def processes(self):
        feed = children(self.process.pid, "meridian feed")
        watch = children((feed or [self.process.pid])[0], "streams.py watch")
        core = children(self.process.pid, "meridian serve")
        return dict(app=[self.process.pid], feed=feed, watch=watch, core=core)

    def hook(self, name, **fields):
        event = dict(hook_event_name=name, session_id=SESSION, cwd=str(self.temp / "work"), **fields)
        return subprocess.Popen([*self.command, "hook", self.key, SESSION], env=dict(self.env, MERIDIAN_TERMINAL=self.key), text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL), json.dumps(event)

    def timed(self, name, **fields):
        started = time.perf_counter()
        process, event = self.hook(name, **fields)
        process.communicate(event)
        return (time.perf_counter() - started) * 1000

    def change(self, state, status, name, sql="SELECT state FROM activity WHERE id=?", **fields):
        """Run a hook. Returns, in seconds, how long until its state was written, and shown."""
        started = time.time()
        process, event = self.hook(name, **fields)
        process.stdin.write(event)
        process.stdin.close()
        read = lambda: (self.db.execute(sql, (self.key,)).fetchone() or [None])[0] == state
        end = time.monotonic() + 20
        while not read():
            if time.monotonic() > end:
                sys.exit(f"FAIL {name} wrote no {state}")
            time.sleep(0.001)
        written = time.time()
        at = self.shown(status, started)
        if not at:
            sys.exit(f"FAIL the sidebar did not show {status} after {name}: {self.status()} {self.lines[-3:]}")
        process.wait()
        return written - started, max(at - written, 0), at - started

    def close(self):
        if getattr(self, "process", None):
            tree = [pid for pids in self.processes().values() for pid in pids]
            for pid in tree:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGKILL)
            self.process.wait()
        self.daemon.close()
        self.socket.unlink(missing_ok=True)
        shutil.rmtree(self.folder, ignore_errors=True)
        subprocess.run(["defaults", "delete", self.bundle], capture_output=True)


WORKING = ("Working", "Working", "PostToolUse"), dict(tool_name="Read", tool_input=dict(file_path="a.md"), tool_response="a")
ASKS = ("Needs you", "Needs input", "Notification"), dict(message="May I?", notification_type="permission_prompt")


def measure(copy):
    found = copy.processes()
    print("processes:", ", ".join(f"{name} {pids[0] if pids else '-'}" for name, pids in found.items()))
    pids = {name: pids[0] for name, pids in found.items() if pids}
    time.sleep(10)  # The first builds, and what they write.
    before, started = {name: cpu(pid) for name, pid in pids.items()}, time.monotonic()
    time.sleep(IDLE)
    seconds = time.monotonic() - started
    print(f"nothing happens, for {seconds:.0f} s; load {load()}; CPU in % of one core: "
          + ", ".join(f"{name} {100 * (cpu(pid) - before[name]) / seconds:.2f}" for name, pid in pids.items()) + " (the app with this probe in it)", flush=True)
    stop = threading.Event()
    other, = copy.db.execute("SELECT id FROM activity WHERE state='Review' AND id!=? AND id IN (SELECT id FROM workstream_terminals) LIMIT 1", (copy.key,)).fetchone()

    def others():
        """Another terminal, whose state changes about twice a second."""
        db, number = sqlite3.connect(copy.home / "activity.sqlite", timeout=10), 0
        while not stop.wait(0.5):
            number += 1
            with db:
                db.execute("UPDATE activity SET detail=? WHERE id=?", (f"probe {number}", other))
    threading.Thread(target=others).start()
    try:
        times = dict(asks=[], works=[], stops=[], permission=[])
        for number in range(ROUNDS):
            times["asks"].append(copy.change(*ASKS[0], **ASKS[1]))
            time.sleep(0.13 * (number % 5))  # Not in step with a look of anybody.
            times["works"].append(copy.change(*WORKING[0], **WORKING[1]))
            if number % 3 == 0:
                times["stops"].append(copy.change("Review", "Waiting", "Stop", last_assistant_message=f"Done {number}."))
                copy.change("Working", "Working", "UserPromptSubmit", prompt="Go on")
                times["permission"].append(copy.change("Needs you", "Needs input", "PermissionRequest", tool_name="Bash",
                                                       tool_input=dict(command="touch a", description="Touch")))
                copy.change(*WORKING[0], **WORKING[1])
        print(f"another terminal's state changes twice a second; load {load()}")
        at_once = times["asks"] + times["works"]
        show("state known at once: written -> sidebar", [1000 * item[1] for item in at_once], 200)
        show("state known at once: hook starts -> sidebar", [1000 * item[2] for item in at_once])
        for name, what in ("stops", "Stop"), ("permission", "PermissionRequest"):
            show(f"{what}: hook starts -> written, which waits for Python", [1000 * item[0] for item in times[name]])
            show(f"{what}: written -> sidebar", [1000 * item[1] for item in times[name]], 200)
        read = dict(tool_name="Read", tool_input=dict(file_path="a.md"))
        bash = lambda command, text: dict(tool_name="Bash", tool_input=dict(command=command), tool_response=dict(stdout=text))
        kinds = [("Notification: the core settles it", 100, 20, "Notification", ASKS[1]),
                 ("SubagentStart: the core settles it", 100, 20, "SubagentStart", dict(agent_id="a1", agent_type="Explore")),
                 ("PreToolUse, Read: Python judges it", 25, 20, "PreToolUse", read),
                 ("PostToolUse, Read: no link and no pipeline", 25, 20, "PostToolUse", dict(read, tool_response="a")),
                 ("PostToolUse, gh pr create with its link", 25, None, "PostToolUse", bash("gh pr create", "https://github.com/o/r/pull/7")),
                 ("PostToolUse, git push: asks gh, here one that answers at once", 25, None, "PostToolUse", bash("git push", "Done.")),
                 ("PostToolUse, Skill: a pipeline's call", 25, None, "PostToolUse", dict(
                     tool_name="Skill", tool_input=dict(skill="superpowers:brainstorming"), tool_response="ok"))]
        print(f"whole hooks; load {load()}")
        for what, count, limit, name, fields in kinds:
            show(what, [copy.timed(name, **fields) for _ in range(count)], limit)
        print(f"load {load()}")
        links = [url for url, in copy.db.execute("SELECT url FROM links WHERE stream=? ORDER BY url", (copy.key,))]
        runs, = copy.db.execute("SELECT count(*) FROM pipeline_runs WHERE stream=?", (copy.key,)).fetchone()
        print(f"what those hooks left: links {', '.join(links) or 'none'}; {runs} pipeline run(s)")
    finally:
        stop.set()


def seen(copy):
    """What a state brings beyond its name, an action's refresh, and the last rows and the error while nothing answers."""
    good = True

    def check(true, text):
        nonlocal good
        good = good and bool(true)
        print(f"  {'ok  ' if true else 'FAIL'} {text}", flush=True)

    def text(what, came="came", after=0.0, seconds=20):
        """When the app began or ceased to show it."""
        def when():
            for line in copy.lines[:]:
                if line.startswith("TEXT ") and line.endswith(f" {came} {what}") and float(line.split()[1]) >= after:
                    return float(line.split()[1])
        return wait(when, seconds)

    def calls(after):
        return [line.split()[1] for line in (copy.home / "probe-calls").read_text().splitlines() if float(line.split()[0]) >= after]
    agent = dict(sql="SELECT state FROM agents WHERE stream=? AND agent='a1'", agent_id="a1", agent_type="Explore")
    for what, state, status, name, fields in (
            ("a turn that failed, by its reason", "Needs you", "Agent error", "StopFailure", dict(error_details="Overloaded.")),
            ("a finished turn", "Review", "Waiting", "Stop", dict(last_assistant_message="Done.")),
            ("a subagent at work beside it", "Working", "Working", "SubagentStart", agent),
            ("the subagent finished", "Finished", "Waiting", "SubagentStop", agent)):
        written, shown, _ = copy.change(state, status, name, **fields)
        check(shown < 1, f"{what}: {status} shown {shown * 1000:.0f} ms after it was written")

    copy.daemon.close()  # Its terminal has ended, so the app offers to start it.
    copy.socket.unlink()
    time.sleep(4)
    pressed = time.time()
    os.kill(copy.process.pid, signal.SIGINFO)
    check(wait(lambda: "PRESS yes Start terminal" in copy.lines, 10), "the row and Start terminal are pressed")
    check(wait(lambda: "open" in calls(pressed), 10), "the app runs `open`")
    time.sleep(12)  # It would run `list` after ten seconds without an answer.
    check("list" not in calls(pressed), "and gets the rows from the feed, without `list`; its calls: " + ", ".join(calls(pressed)))
    copy.listen()
    time.sleep(3)
    copy.change(*WORKING[0], **WORKING[1])
    started = time.time()
    copy.timed("PreToolUse", tool_name="Read", tool_input=dict(file_path="a.md"))
    at = text("Reading a.md", after=started)
    check(at and at - started < 2, f"the tool line, in the inspector: shown {(at - started) * 1000 if at else -1:.0f} ms after its hook started, "
                                   "looked for ten times a second")

    refused, rows = copy.home / "probe-refuses", len(copy.lines)
    refused.touch()
    began = time.time()
    for name in ("feed", "watch"):
        for pid in copy.processes()[name]:
            os.kill(pid, signal.SIGKILL)
    at = text("Probe error: list", after=began, seconds=30)
    check(at and 10 <= at - began < 16, f"the bridge fails from now on: the error is shown after {at - began if at else -1:.1f} s")
    check(not any(line.startswith("ROW") for line in copy.lines[rows:]) and copy.status()[1] == "Working", "the row stays all the time")
    refused.unlink()
    again = time.time()
    gone = text("Probe error: list", "went", after=again, seconds=40)
    check(gone, f"the bridge works again: the error is gone after {gone - again if gone else -1:.1f} s")
    # `list` can answer before the feed's next start, which waits longer after each failure.
    print("  running then:", ", ".join(f"{name} {pids[0] if pids else '-'}" for name, pids in copy.processes().items()))
    written, shown, _ = copy.change(*ASKS[0], **ASKS[1])
    check(shown < 10, f"Needs input is shown {shown * 1000:.0f} ms after it was written")
    back = wait(lambda: copy.processes()["watch"], 40)
    check(back, f"the feed runs again {time.time() - again:.1f} s after the bridge does")
    time.sleep(4)
    written, shown, _ = copy.change(*WORKING[0], **WORKING[1])
    check(shown < 1, f"then Working is shown {shown * 1000:.0f} ms after it was written")
    print("PASS" if good else "FAIL")
    return 0 if good else 1


def faults(copy, program):
    good = True

    def right(when, seconds=30):
        """The sidebar follows two more changes."""
        nonlocal good
        for (state, status, name), fields in (ASKS, WORKING):
            written, shown, _ = copy.change(state, status, name, **fields)
            good = good and shown < seconds
            print(f"  {'ok  ' if shown < seconds else 'FAIL'} {when}: {status} shown {shown * 1000:.0f} ms after it was written", flush=True)

    def killed(name, back):
        old = copy.processes()[name][0]
        before = len(copy.lines)
        os.kill(old, signal.SIGKILL)
        when = time.monotonic()
        right(f"the {name} is killed", 10)
        new = wait(lambda: [pid for pid in copy.processes()[name] if pid != old], back)
        nonlocal good
        good = good and bool(new)
        print(f"  {'ok  ' if new else 'FAIL'} another {name} runs, seen {time.monotonic() - when:.1f} s after it")
        time.sleep(3)
        right(f"with the new {name}", 1)
        said = [line.rsplit(" · ", 1)[-1] for line in copy.lines[before:] if line.startswith("ROW ") and " · " in line]
        twice = said != ["Needs input", "Working"] * (len(said) // 2)
        good = good and not twice
        print(f"  {'FAIL' if twice else 'ok  '} the row said, in turn: {', '.join(said)}")
    right("at first", 1 if program else 20)
    if program:
        killed("feed", 10)
        killed("watch", 10)
        killed("core", 70)
        for owner in ("python", "core"):
            count = len(copy.lines)
            os.kill(copy.process.pid, signal.SIGUSR2)
            pressed = wait(lambda: any("PRESSED yes " + TITLES[owner] in line for line in copy.lines[count:]), 30)
            now = wait(lambda: copy.db.execute("SELECT owner FROM activity_owner").fetchone()[0] == owner, 30)
            good = good and bool(pressed and now)
            print(f"  {'ok  ' if pressed and now else 'FAIL'} the button: the owner is {owner}")
            right(f"with {owner} as the owner", 1)
    found = copy.processes()
    print("  processes:", ", ".join(f"{name} {pids[0] if pids else '-'}" for name, pids in found.items()))
    if (copy.temp / "starts").exists():
        print("  the app called the broken program with:", ", ".join((copy.temp / "starts").read_text().split()))
    tree = {name: pids for name, pids in found.items() if name != "app"}
    copy.process.kill()  # As when it crashes.
    copy.process.wait()
    alive = lambda: [pid for pids in tree.values() for pid in pids if subprocess.run(["ps", "-p", str(pid)], capture_output=True).returncode == 0]
    wait(lambda: not alive(), 10)
    good = good and not alive()
    print(f"  {'FAIL ' + str(alive()) if alive() else 'ok  '} the app is killed, and {', '.join(name for name, pids in tree.items() if pids)} ended with it")
    print("PASS" if good else "FAIL")
    return 0 if good else 1


def up(copy, build):
    started = time.time()
    copy.launch()
    if not wait(lambda: copy.status()[1], 45):
        sys.exit("FAIL the sidebar never showed the workstream\n" + "\n".join(copy.lines[-8:]))
    print(f"{Path(build).parent.name}: the sidebar has its rows {copy.status()[0] - started:.1f} s after the launch; "
          f"{copy.db.execute('SELECT count(*) FROM activity').fetchone()[0]} terminals; load {load()}", flush=True)


def main(build, home, mode=None, older=None):
    home = Path(home).resolve()
    if not (home / "activity.sqlite").is_file() or home == REAL.resolve():
        sys.exit("Give a scratch home with a copied activity.sqlite.")
    temp = Path(tempfile.mkdtemp(prefix="mfa.", dir="/tmp")).resolve()
    copy = None
    try:
        copy = Copy(Path(build).resolve(), home, temp, program={"--without-program": "none", "--broken-program": "broken"}.get(mode, "its own"))
        copy.texts = "Probe error: list|Reading a.md" if mode == "--seen" else ""
        up(copy, build)
        if mode == "--seen":
            return seen(copy)
        if mode == "--then":
            failed = faults(copy, False)
            copy.close()
            copy = Copy(Path(older).resolve(), home, temp, again=copy)
            up(copy, older)
            return faults(copy, False) or failed
        if mode:
            return faults(copy, mode == "--faults")
        measure(copy)
        return 0
    finally:
        if copy:
            copy.close()
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    if len(sys.argv) < 3 or sys.argv[3:] not in ([], ["--faults"], ["--seen"], ["--without-program"], ["--broken-program"], ["--then", sys.argv[-1]]):
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
