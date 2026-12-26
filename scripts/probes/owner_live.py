#!/usr/bin/env python3
"""A real Claude Code session in a terminal of a copied app, with the core as the owner of agent activity: Claude's own
permission prompt is answered by keys, and the app's buttons switch the owner while the session works in a turn.

Usage: env -u MERIDIAN_HOME owner_live.py BUILD_APP     (build.sh's Meridian.app; one session with Haiku, 3 minutes)

The copy is made as switch_app.py makes it: its own bundle ID, HOME and data folder, no window, no notifications, and a
bridge that runs for the app only what reads, the hooks and the settings' own actions. The workstream is made and opened
by the copy's own bridge, as the app does it, so Claude runs under the copy's `meridian-host` with the settings that
`streams.settings` writes for it. This probe attaches to the terminal as the app does, reads it and types into it.

HOME is a folder of the probe, so that no setting, transcript or log of the user is read or written. It has one link, to
the folder of the login keychain, where Claude finds its login. A second hook beside Meridian's keeps what Claude sends.

Part 1: the core owns the tables. Claude is asked to run `touch`, which its own prompt holds: once the answer is yes, and
once it is no, which must take the terminal out of "Needs you" with nothing else sent. Every change of the terminal's
rows is printed with its time.
Part 2: the button gives the tables to Python, and a No must do the same there. Then Claude runs a script 24 times in
one turn, and meanwhile the buttons give the tables to the core, to Python and to the core again. The script only
appends its number to a file.

It refuses to run when MERIDIAN_HOME is the user's data folder, and before the first write it checks that no path it will
use belongs to the installed app. It stops only what it started. Exits with 1 when anything is not as it should be.
"""
import collections
import contextlib
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pty
import re
import shutil
import signal
import sqlite3
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time

import switch_app
from switch_app import COUNTED, TITLES, WRAPPER, compared, wait

HERE = Path(__file__).resolve().parent
REAL = Path.home() / "Library/Application Support/Meridian"
EVENTS = ("SessionStart", "UserPromptSubmit", "PermissionRequest", "PermissionDenied", "PreToolUse", "Notification", "PostToolUse",
          "PostToolUseFailure", "Stop", "StopFailure", "SubagentStart", "SubagentStop", "Interrupt")
# Claude has hooks for more events than Meridian asks for. They show what it could have told Meridian.
OTHERS = ("PostToolBatch", "UserPromptExpansion", "Elicitation", "ElicitationResult", "TaskCreated", "TaskCompleted",
          "TeammateIdle", "CwdChanged", "PreCompact", "PostCompact", "SessionEnd")
STEPS = 24
ALLOWED = "Run exactly this shell command once, with the Bash tool: touch allowed.txt   Then answer with exactly: First done."
DENIED = "Run exactly this shell command once, with the Bash tool: touch denied.txt   Then answer with exactly: Second done."
AGAIN = "Run exactly this shell command once, with the Bash tool: touch again.txt   Then answer with exactly: Fourth done."
AFTER = "Run nothing. Answer with exactly: Third done."
WORK = (f"Run the script ./step.sh {STEPS} times with the Bash tool: ./step.sh 1, then ./step.sh 2, and so on up to ./step.sh {STEPS}. "
        "Each run is a tool call of its own, with nothing else in it. Start the next one only when the one before has ended. "
        "Then answer with exactly: All steps done.")
KEYS = dict(up=b"\x1b[A", down=b"\x1b[B", enter=b"\r")


def clock(at):
    return datetime.datetime.fromtimestamp(at, datetime.timezone.utc).strftime("%H:%M:%S.%f")[:-3]


def sockets(root):
    """The folder of a data folder's terminals, as meridian_paths names it."""
    return Path(f"/tmp/meridian-{hashlib.sha256(str(root).encode()).hexdigest()[:12]}-{os.getuid()}")


def short(text, length=74):
    text = " ".join(str(text or "").split())
    return text if len(text) <= length else text[:length - 1] + "…"


class Terminal:
    """What the app's terminal view is to a session: the copy's bridge attached to its host, in a PTY."""
    def __init__(self, command, env):
        self.pid, self.fd = pty.fork()
        if not self.pid:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 130, 0, 0))
            os.execve(command[0], command, env)
        self.data = b""
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        with contextlib.suppress(OSError):
            while data := os.read(self.fd, 65536):
                self.data += data

    def text(self, since=0):
        data = re.sub(rb"\x1b\[\d*[CG]", b" ", self.data[since:])
        data = re.sub(rb"\x1b\[\d*;?\d*H|\x1b\[\d*[ABEF]", b"\n", data)
        data = re.sub(rb"\x1b\[[0-9;?<>=:]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[=>78]|\r", b"", data)
        return data.decode(errors="replace")

    def key(self, key):
        os.write(self.fd, KEYS.get(key, key.encode()))

    def ask(self, prompt):
        """Type a prompt and send it, as a person does."""
        os.write(self.fd, prompt.encode())
        time.sleep(1.5)
        self.key("enter")

    def close(self):
        with contextlib.suppress(ProcessLookupError):
            os.kill(self.pid, signal.SIGKILL)
        os.waitpid(self.pid, 0)


class Rows(threading.Thread):
    """Prints each change of the terminal's rows and of the owner, looked at 40 times a second."""
    def __init__(self, path, key):
        super().__init__(daemon=True)
        self.path, self.key, self.now, self.all, self.ended = path, key, None, [], False

    def look(self, db):
        owner = db.execute("SELECT owner FROM activity_owner").fetchone()
        row = db.execute("SELECT state,detail FROM activity WHERE id=?", (self.key,)).fetchone() or (None, None)
        reason = db.execute("SELECT detail,reason FROM activity_reasons WHERE id=?", (self.key,)).fetchone()
        tool = db.execute("SELECT phrase FROM manager_tools WHERE terminal=?", (self.key,)).fetchone()
        return owner[0], *row, reason[1] if reason and reason[0] == row[1] else None, tool[0] if tool else None

    def run(self):
        db = sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True, timeout=10)
        while not self.ended:
            with contextlib.suppress(sqlite3.OperationalError):
                db.execute("BEGIN")
                found = self.look(db)
                db.execute("COMMIT")
                if found != self.now:
                    self.now = found
                    self.all.append((time.time(), found))
                    print(f"  {clock(time.time())} rows    {self.shown()}", flush=True)
            time.sleep(0.025)
        db.close()

    def shown(self):
        owner, state, detail, reason, tool = self.now
        return f"owner {owner:6} | {state}: {short(detail)} | reason: {reason or '-'} | tool: {short(tool, 40) or '-'}"


def main(build):
    chosen = os.environ.get("MERIDIAN_HOME")
    if chosen and Path(chosen).expanduser().resolve() == REAL.resolve():
        sys.exit("REFUSED: MERIDIAN_HOME is the installed app's data folder. Run it with `env -u MERIDIAN_HOME`.")
    build = Path(build).resolve()
    temp = Path(tempfile.mkdtemp(prefix="mol.", dir="/tmp")).resolve()
    copy, user, home, work = temp / "Meridian.app", temp / "user", temp / "home", temp / "work"
    bundle, app, terminal, rows, key, good = f"local.meridian.owner-live-{os.getpid()}", None, None, None, None, True
    ours = sockets(home)
    installed = subprocess.run(["pgrep", "-f", "^/Applications/Meridian.app/Contents/MacOS/Meridian"], capture_output=True, text=True).stdout.split()

    def said(done, text, *more):
        nonlocal good
        good = good and bool(done)
        print(f"{'ok  ' if done else 'FAIL'} {text}", *more, flush=True)
        return done

    def need(done, text):
        """Without this the rest shows nothing."""
        if not said(done, text):
            sys.exit("FAIL")
    try:
        used = dict(data=home, database=home / "activity.sqlite", core=home / "core.sock", spool=home / "spool", events=home / "events", sockets=ours)
        real = {REAL.resolve(), sockets(REAL), sockets(REAL.resolve())}
        clear = not any(path == other or other in path.parents or path in other.parents for path in used.values() for other in real)
        said(clear, "no path of this run is the installed app's: " + ", ".join(f"{name} {path}" for name, path in used.items()))
        if not clear or ours.exists():
            sys.exit("REFUSED: a path of this run is in use.")

        subprocess.run(["cp", "-cR", build, copy], check=True)
        for folder in (user / "Library", user / ".claude", home, work, temp / "bin", temp / "sent"):
            folder.mkdir(parents=True, mode=0o700)
        (user / "Library/Keychains").symlink_to(Path.home() / "Library/Keychains")
        (user / ".claude.json").write_text(json.dumps(dict(hasCompletedOnboarding=True, theme="dark")))
        keep = f"f=$(mktemp {temp}/sent/XXXXXXXX) && cat > \"$f\""
        (user / ".claude/settings.json").write_text(json.dumps(dict(
            permissions=dict(defaultMode="default", allow=["Bash(./step.sh:*)"]),  # New sessions are in auto mode, which seldom asks.
            hooks={name: [dict({"matcher": "permission_prompt|elicitation_dialog"} if name == "Notification" else {},
                               hooks=[dict(type="command", command=keep)])] for name in EVENTS + OTHERS})))
        (work / "step.sh").write_text("#!/bin/sh\necho \"$1\" >> steps.txt\nsleep 1\necho \"step $1 is done\"\n")
        (work / "step.sh").chmod(0o755)
        setup = temp / "bin/claude"  # The app's setup check asks it. It is not in the terminal's PATH.
        setup.write_text("#!/bin/sh\n[ \"$*\" = 'auth status' ] && echo '{\"loggedIn\": true}' && exit\nexit 1\n")
        setup.chmod(0o755)
        resources, program = copy / "Contents/Resources", copy / "Contents/Helpers/meridian"
        (resources / "streams.py").rename(resources / "streams_real.py")
        (resources / "streams.py").write_text(WRAPPER)
        subprocess.run(["/usr/libexec/PlistBuddy", "-c", f"Set CFBundleIdentifier {bundle}", copy / "Contents/Info.plist"], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", copy], check=True, capture_output=True)
        subprocess.run(["clang", "-fobjc-arc", "-dynamiclib", "-framework", "Cocoa", "-framework", "UserNotifications",
                        HERE / "WatchAppProbe.m", "-o", temp / "probe.dylib"], check=True)
        said(compared(build, copy, temp), f"the copy is the build, and the build is this commit; its bundle ID is {bundle}")
        base = dict(HOME=str(user), MERIDIAN_HOME=str(home), SHELL="/bin/sh", TMPDIR=os.environ.get("TMPDIR", "/tmp"),
                    USER=os.environ["USER"], LANG="en_US.UTF-8", TERM="xterm-256color", PYTHONDONTWRITEBYTECODE="1")
        env = dict(base, PATH=f"{temp}/bin:/usr/bin:/bin:/usr/sbin")
        claude = Path(shutil.which("claude")).parent
        session = dict(base, PATH=f"/usr/bin:/bin:/usr/sbin:{claude}", ANTHROPIC_MODEL="haiku", DISABLE_AUTOUPDATER="1")
        python = "/usr/bin/python3"

        def bridge(*args):
            done = subprocess.run([python, resources / "streams_real.py", *args], env=session, cwd=work, capture_output=True, text=True, timeout=120)
            if done.returncode:
                sys.exit(f"FAIL {args[0]}: {done.stderr[-800:]}")
            return done.stdout.strip()

        def listed():
            """The terminal as the bridge gives it to the app's sidebar."""
            found = next(item for row in json.loads(bridge("list")) for item in row["terminals"] if item["id"] == key)
            return f"sidebar {found['state']}: {short(found['detail'])} | reason: {found.get('reason') or '-'}"

        key = bridge("create", "Probe", str(work), "", "claude")
        bridge("list")  # Makes the database, which the user's folder has. Without one the app's core tries again after a minute.
        log = temp / "log"
        app = subprocess.Popen([copy / "Contents/MacOS/Meridian", "-didMigrateBrandPreferences", "YES"], stdout=subprocess.DEVNULL,
                               env=dict(env, DYLD_INSERT_LIBRARIES=str(temp / "probe.dylib"), PROBE_PRESS="|".join(TITLES.values())),
                               stderr=log.open("a"))
        db = sqlite3.connect(home / "activity.sqlite", timeout=20)

        def owner():
            with contextlib.suppress(sqlite3.OperationalError):
                return db.execute("SELECT owner FROM activity_owner").fetchone()[0]
            return "python"

        def children(pid, what):
            return subprocess.run(["pgrep", "-P", str(pid), "-f", what], capture_output=True, text=True).stdout.split()

        def core():
            return next(iter(children(app.pid, "meridian serve")), None)

        def path_of(pid):
            """The program that a process runs, as the kernel has it."""
            names = subprocess.run(["/usr/sbin/lsof", "-w", "-a", "-d", "txt", "-Fn", "-p", str(pid)], capture_output=True, text=True).stdout
            return next((line[1:] for line in names.splitlines() if line.startswith("n")), "nothing")

        def files_of(pid):
            """The databases and sockets of Meridian that a process has open."""
            names = subprocess.run(["/usr/sbin/lsof", "-n", "-P", "-w", "-Fn", "-p", str(pid)], capture_output=True, text=True).stdout.splitlines()
            return sorted({name[1:].replace("/private/tmp", "/tmp") for name in names
                           if re.search(r"activity\.sqlite|\.sock\b|/meridian-[0-9a-f]{12}|Application Support/Meridian", name)})

        def checked():
            """Where the programs of the app, its children and the terminal's host are, and what they have open."""
            hosts = subprocess.run(["/usr/sbin/lsof", "-t", "-U", "-a", "-c", "meridian-host", str(ours / key)], capture_output=True, text=True).stdout.split()
            said(len(hosts) == 1 and core(), "the app has a core, and the terminal one host")
            for pid in [str(app.pid), *children(app.pid, "."), *hosts]:
                command = subprocess.run(["ps", "-o", "command=", "-p", pid], capture_output=True, text=True).stdout.strip()
                if not command:
                    continue  # It has ended meanwhile.
                runs = path_of(pid)
                # The bridge runs in the system's Python, and caffeinate is the system's too.
                script = next((part for part in command.split() if part.endswith(".py")), None)
                runs = runs if runs.startswith(str(copy)) else script or runs
                files = files_of(pid)
                good_files = all(file.startswith((str(temp).replace("/private/tmp", "/tmp"), str(ours))) for file in files)
                said(good_files and (runs.startswith(str(copy)) or runs == "/usr/bin/caffeinate"),
                     f"{pid} runs {runs}; open: {', '.join(files) or 'no database or socket of Meridian'}")
        need(wait(lambda: owner() == "core" and core(), 40), "the app starts and its core takes the tables over")
        db.executescript(COUNTED)

        bridge("open", key)
        checked()
        rows = Rows(home / "activity.sqlite", key)
        rows.start()
        terminal = Terminal([python, str(resources / "streams_real.py"), "attach", key], session)
        if wait(lambda: re.search(r"trust", terminal.text(), re.I), 25):
            print(f"  {clock(time.time())} terminal asks whether to trust the empty folder; keys: down to Yes, Enter")
            time.sleep(2)
            mark = len(terminal.data)
            terminal.key("down")
            wait(lambda: re.search(r"❯\s*Yes", terminal.text(mark)), 5)
            terminal.key("enter")
        need(wait(lambda: rows.now and "Claude is ready" in (rows.now[2] or ""), 40), "Claude is ready in the terminal of the copy")
        command = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True).stdout
        mine = [line for line in command.splitlines() if "--session-id" in line and str(temp) in line and "terminal-run" not in line]
        said(len(mine) == 1 and f"{program} hook {key}" in mine[0], f"Claude's settings call {program} hook {key} …")
        time.sleep(2)

        def turn(since, names=EVENTS):
            """The events that Claude has sent since then, of those that Meridian asks for or of others."""
            found = []
            for path in sorted((temp / "sent").iterdir(), key=lambda path: path.stat().st_mtime_ns):
                if path.stat().st_mtime >= since:
                    with contextlib.suppress(ValueError):
                        event = json.loads(path.read_text())
                        if event["hook_event_name"] in names:
                            found.append((path.stat().st_mtime, event))
            return found

        def lines():
            return [json.loads(line) for path in sorted((home / "events").glob("*.jsonl")) for line in path.open()]

        def told(since):
            """Print the event log's lines from then on, each beside what the core has of the event."""
            db.commit()
            ids = {name: (whole, done) for name, whole, done in db.execute(
                "SELECT core_log.id,(SELECT whole FROM core_applied WHERE core_applied.id=core_log.id),done FROM core_log WHERE core_log.id IS NOT NULL")}
            for line in lines():
                if line["time"] < since or line["provider"] != "claude":
                    continue
                event = line["event"]
                stored = next((entry for name, entry in ids.items() if abs(float(name.split("-")[0]) - line["time"]) < 0.0005), None)
                sides = [(line.get(side, {}).get("activity") or [None] * 3)[1:3] for side in ("before", "after")]
                print(f"  {clock(line['time'])} line    {event['hook_event_name']:17} {event.get('tool_name', ''):5}"
                      + " -> ".join(f"{state}: {short(detail, 44)}" for state, detail in (sides if sides[0] != sides[1] else sides[:1]))
                      + (f"; FAILED {line['failed']}" if "failed" in line else "")
                      + (f"; core_applied whole={stored[0]}, core_log done {clock(stored[1])}" if stored and stored[1] else "; by Python alone"))
                yield line, stored

        def prompted(prompt, answer, marker, who):
            """Ask for a command that Claude's own prompt holds, and answer that by its number. Returns when both began."""
            print(f"\n{answer.upper()}: {prompt}")
            began, mark = time.time(), len(terminal.data)
            print(f"  {clock(began)} before  {rows.shown()}\n  {clock(time.time())} {listed()}")
            terminal.ask(prompt)
            asked = wait(lambda: re.search(r"proceed\?.*\d\. No", terminal.text(mark), re.S), 60)
            need(asked, f"Claude's own prompt is in the terminal at {clock(time.time())}, and {marker} is {'there' if (work / marker).exists() else 'not there'}")
            question = terminal.text(mark)
            question = question[question.rfind("Bash command") if "Bash command" in question else question.rfind("touch"):]
            print("\n".join("    | " + short(line, 110) for line in question.splitlines() if re.search(r"touch|proceed|\d\. ", line)))
            wait(lambda: False, 9)  # Claude sends its notification a few seconds later.
            print(f"  {clock(time.time())} waits   {rows.shown()}\n  {clock(time.time())} {listed()}")
            said(rows.now[0] == who and rows.now[1] == "Needs you" and rows.now[3] == "permission",
                 "while it waits the terminal needs the owner, with the reason of a permission")
            options = dict((label.split()[0].strip(",").lower(), number) for number, label in re.findall(r"(\d)\. (Yes\b|No\b)", question)[::-1])
            pressed = time.time()
            print(f"  {clock(pressed)} key     {options[answer]} ({answer})")
            terminal.key(options[answer])
            return began, pressed

        def left_alone(began, pressed, who):
            """After a No, with nothing else sent: the terminal needs nobody, and it stays so."""
            ended = (who, "Ready", "Turn interrupted.", None, None)
            wait(lambda: rows.now == ended, 5)
            at = next((at for at, found in rows.all if at > pressed and found == ended), None)
            wait(lambda: False, 8)
            print(f"  {clock(time.time())} {time.time() - pressed:.0f} s after the answer, with nothing else sent: {rows.shown()}\n  {clock(time.time())} {listed()}")
            said(at and rows.now == ended, f"the No alone ends the turn {f'after {at - pressed:.2f} s' if at else 'NEVER'}: Ready, with no reason and no running tool")
            for names, what in ((EVENTS, "that Meridian asks for"), (OTHERS, "that Meridian does not ask for")):
                found = [event["hook_event_name"] + (f" (reason: {event['reason']})" if "reason" in event else "") for _, event in turn(began, names)]
                print(f"  Claude's events of this turn {what}: {', '.join(found) or 'none'}")
            kept = [line["event"].get("reason") for line in lines() if line["time"] >= began and line["event"].get("hook_event_name") == "Interrupt"]
            said(kept == ["permission_denied"], f"the event log has one line of the Interrupt, with its reason: {kept}")

        print("\nPart 1: a permission prompt that is answered in the terminal")
        for prompt, answer, marker in ((ALLOWED, "yes", "allowed.txt"), (DENIED, "no", "denied.txt")):
            began, pressed = prompted(prompt, answer, marker, "core")
            if answer == "yes":
                need(wait(lambda: rows.now[1] == "Review", 60), "the turn ends")
                said(not turn(began, ("Interrupt",)), "a Yes is no Interrupt")
            else:
                left_alone(began, pressed, "core")
                print(f"\nTHE NEXT EVENT: {AFTER}")
                terminal.ask(AFTER)
                said(wait(lambda: rows.now[1] == "Review" and "Third" in rows.now[2], 60), "the next turn ends")
            time.sleep(3)
            print(f"  {clock(time.time())} at end  {rows.shown()}\n  {clock(time.time())} {listed()}")
            made = (work / marker).exists()
            said(made == (answer == "yes"), f"{marker} is {'there: the command ran' if made else 'not there: the command did not run'}")
            found = list(told(began))
            said(found and all(stored and stored[1] and "failed" not in line for line, stored in found),
                 f"{len(found)} lines, each of an event that the core has applied and logged")
        print(f"  activity_owner: {db.execute('SELECT owner,since FROM activity_owner').fetchall()}; core_applied: "
              f"{db.execute('SELECT count(*) FROM core_applied').fetchone()[0]} rows; core_log: {db.execute('SELECT count(*) FROM core_log').fetchone()[0]} rows, "
              f"{db.execute('SELECT count(*) FROM core_log WHERE line IS NOT NULL').fetchone()[0]} not in the file yet")

        print("\nPart 2: the buttons, while the session works in a turn")
        switches = []

        def press(to):
            switches.append(time.time())
            count = log.read_text().count("PRESSED yes " + TITLES[to])
            print(f"  {clock(time.time())} before  {rows.shown()}")
            app.send_signal(signal.SIGUSR2)
            pressed = wait(lambda: log.read_text().count("PRESSED yes " + TITLES[to]) > count, 30)
            print(f"  {clock(time.time())} PRESSED “{TITLES[to]}”")
            need(pressed and wait(lambda: owner() == to and (to == "python" or core()), 40), f"the tables are {'the core' if to == 'core' else 'Python'}'s")
            wait(lambda: rows.now[0] == to, 5)
            switches[-1] = switches[-1], time.time()
            print(f"  {clock(time.time())} after   {rows.shown()}")

        def steps():
            return (work / "steps.txt").read_text().split() if (work / "steps.txt").exists() else []
        press("python")
        left_alone(*prompted(AGAIN, "no", "again.txt", "python"), "python")
        print(f"\n{WORK}")
        began = time.time()
        terminal.ask(WORK)
        for at, to in ((3, "core"), (8, "python"), (13, "core")):
            need(wait(lambda: len(steps()) >= at, 90), f"the session works: {len(steps())} steps are done")
            press(to)
        during = len(steps())
        said(rows.now[1] == "Working" and during < STEPS, f"the turn is still going on after the last press, at step {during}")
        said(wait(lambda: rows.now[1] == "Review", 150), "the session goes on and ends its turn")
        time.sleep(4)
        print(f"  {clock(time.time())} at end  {rows.shown()}\n  {clock(time.time())} {listed()}")
        said(steps() == [str(n) for n in range(1, STEPS + 1)], f"the steps that ran: {' '.join(steps())}")
        owners = collections.Counter()
        for line, stored in told(began):
            owners["the core has it in core_log" if stored else "Python wrote it alone"] += 1
        print("  the lines of this turn: " + ", ".join(f"{count} {what}" for what, count in owners.items()))
        said(len(owners) == 2, "both owners wrote lines in this turn")
        checked()

        print("\nThe whole session")

        def count(events):
            """The events by what the log keeps of them. It leaves out prompts, commands and answers of tools."""
            return collections.Counter((event["hook_event_name"], event.get("tool_name"), (event.get("tool_input") or {}).get("description"),
                                        event.get("message"), event.get("last_assistant_message")) for event in events)
        sent, logged = [event for _, event in turn(0)], [line for line in lines() if line["provider"] == "claude"]
        missing, more = count(sent) - count(line["event"] for line in logged), count(line["event"] for line in logged) - count(sent)
        failed = [line for line in logged if "failed" in line]
        said(not (missing or more or failed), f"{len(sent)} events sent by Claude, {len(logged)} lines: {sum(missing.values())} without a line, "
             f"{sum(more.values())} lines too many, {len(failed)} that say a hook failed")
        print("  " + ", ".join(f"{number} {name}" for name, number in collections.Counter(event["hook_event_name"] for event in sent).items()))
        if missing or more:
            print("  missing", dict(missing), "too many", dict(more))
        db.commit()
        written = collections.Counter((what, mark) for what, mark in db.execute("SELECT what,mark FROM written WHERE terminal=?", (key,)))
        ids = [float(name.split("-")[0]) for name, in db.execute("SELECT id FROM core_log WHERE id IS NOT NULL")]
        # What each event writes, by its line. A tool's line is written before the call; the end of a turn is its answer.
        whole, same = collections.Counter(), 0
        for line in logged:
            event, name = line["event"], line["event"]["hook_event_name"]
            if name == "PreToolUse":
                whole["tool", (event.get("tool_input") or {}).get("description") or "Running a command"] += 1
                continue
            says = {"SessionStart": "Claude is ready for a prompt.", "UserPromptSubmit": "Claude is working on your request.",
                    "PermissionRequest": f"Permission requested for {event.get('tool_name')}.", "Notification": event.get("message"),
                    "PostToolUse": "Claude is continuing.", "Interrupt": "Turn interrupted.", "Stop": event.get("last_assistant_message")}.get(name)
            if says in (line.get("before", {}).get("activity") or ()) and any(abs(at - line["time"]) < 0.0005 for at in ids):
                same += 1  # The core does not write a row that says so already. Python does.
            else:
                whole["state", says] += 1
        made = written
        said(made == whole, f"{sum(whole.values())} writes expected, one for each event but {same} of the core's whose row said the same already: "
             f"{sum((whole - made).values())} missing, {sum((made - whole).values())} too many")
        chain = sorted(lines(), key=lambda line: line["time"])
        # Known, task mx-v6q2.25: an event that meets a press can have a line without the rows before it. Nothing else may.
        bare = [line for line in chain if "before" not in line]
        for number, line in enumerate(bare, 1):
            ends = line["time"] + line.get("seconds", 0)
            said(any(line["time"] <= end and ends >= start for start, end in switches), f"mx-v6q2.25, {number} of {len(bare)}: the line of "
                 f"{line['event'].get('hook_event_name')} from {clock(line['time'])} to {clock(ends)} has no rows before it; it must span a press")
        print(f"  lines without the rows before the event (mx-v6q2.25): {len(bare)}")
        broken = [later["event"].get("hook_event_name") for line, later in zip(chain, chain[1:])
                  if later not in bare and line["after"] != later["before"]]
        said(not broken, f"{len(chain)} lines with the bridge's own: {len(broken)} found other rows than the line before it had left", *broken)
        if made != whole:
            print("  missing", dict(whole - made), "too many", dict(made - whole))
        left = [path.name for path in (home / "spool").glob("*")] if (home / "spool").exists() else []
        said(not left, f"{len(left)} events left in the spool")
        now = subprocess.run(["pgrep", "-f", "^/Applications/Meridian.app/Contents/MacOS/Meridian"], capture_output=True, text=True).stdout.split()
        said(now == installed, f"the installed app runs as before, as process {', '.join(installed) or 'none'}")
        said(not files_of(os.getpid()) or all(str(temp).replace("/private/tmp", "/tmp") in name for name in files_of(os.getpid())), "this probe has no file of the installed app open")
        print("PASS" if good else "FAIL")
        return 0 if good else 1
    finally:
        if rows:
            rows.ended = True
        if key and ours.exists():
            subprocess.run(["/usr/bin/python3", copy / "Contents/Resources/streams_real.py", "close-terminal", key],
                           env=dict(os.environ, HOME=str(user), MERIDIAN_HOME=str(home)), capture_output=True)
            time.sleep(1)
        if terminal:
            terminal.close()
        if app and app.poll() is None:
            app.send_signal(signal.SIGUSR1)  # It quits as from its menu, and its core with it.
            with contextlib.suppress(subprocess.TimeoutExpired):
                app.wait(15)
            if app.poll() is None:
                app.kill()
                app.wait()
        # What is left of the session runs from the copy or in its folder.
        for line in subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout.splitlines():
            pid, command = line.split(None, 1)
            if str(temp) in command and int(pid) != os.getpid():
                print(f"stopped what was left: {pid} {short(command.replace(str(temp), '…'), 90)}")
                with contextlib.suppress(ProcessLookupError):
                    os.kill(int(pid), signal.SIGTERM)
        with contextlib.suppress(FileNotFoundError):
            (user / "Library/Keychains").unlink()  # The link, not the folder.
        if os.environ.get("PROBE_KEEP"):
            (temp / "screen").write_bytes(terminal.data if terminal else b"")
            print("kept", temp)
        else:
            if temp.parent == Path("/tmp").resolve() and temp.name.startswith("mol.") and not (user / "Library/Keychains").is_symlink():
                shutil.rmtree(temp, ignore_errors=True)
            if ours.is_dir() and not ours.is_symlink():
                shutil.rmtree(ours, ignore_errors=True)
        subprocess.run(["defaults", "delete", bundle], capture_output=True)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1]))
