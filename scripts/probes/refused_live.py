#!/usr/bin/env python3
"""The owner refuses a permission in a terminal of a copied app, with the real Claude Code, while another prompt is queued. Does
the terminal say that Claude goes on, and does Meridian keep its own message out of that turn?

Usage: env -u MERIDIAN_HOME refused_live.py BUILD_APP [taken | asked | allowed | core|python new|old work|quick|taken|asked|allowed]
       (BUILD_APP: build.sh's Meridian.app; without more six sessions at once: work for both owners with both commands, quick
       for the core with the new one and for Python with the old; only taken: that for both owners with both commands; new: the
       hooks run `meridian hook`, old: `streams.py hook`; work: cases 1, 2 and 5, quick: 3 and 4, taken: 6 to 11, asked: 12,
       allowed: 13 to 15, the last two for the core with the new command and for Python with the old; Haiku, a little over a minute)

Each session has a copy of the app, a HOME and a data folder of its own, as compact_live.py makes them, and its own core or
the file that keeps the tables Python's. The app itself is not started, and nothing of the installed one is touched.

1. A prompt is queued while Claude writes, and then its permission prompt is answered with No: Working at once and until the
   answer to the queued prompt, which runs a script first, then Review. A message that the workstream's parent sends meanwhile
   (`streams.py tell`) must wait, and the next `substream-tick` after the turn types it.
2. The same with Esc in the permission prompt.   3. The queued prompt is answered at once, about half a second after the No: Review,
   and it stays so.   4. The queued prompt asks for a permission too, and gets a No again: Ready, because Claude took all that was
   queued at the first one.   5. No with nothing queued: Ready, and it stays so.
6. A prompt comes while a command runs, Claude takes it into the turn when that has ended, and its next command gets a No: Ready, and
   it stays so. A message of the parent is then typed at once, and Claude answers it.   7. The same with Esc in the next command,
   while it runs.   8. The No in a turn with nothing queued, right after: Ready.   9. As 6, while a command in the background ends in
   the same turn.   10. Esc in a running command, while the prompt still waits: Working until the answer to it, then Review.
   11. Ctrl+C in a running command, with nothing queued: Ready.
12. A prompt typed before is sent just as Claude opens its permission prompt, so that its hook begins less than a second after the
   permission's (`activity_writes.JUST`): Needs you while Claude's prompt is open, Working after a No, and Review after the answer.
   Up to twelve tries press Enter at different moments after the hook of the tool, and the output says how far apart the hooks were.
13. Esc in a command that the owner has allowed, while a prompt is queued: Working at once, although Claude uses no tool for the
   answer, then Review.   14. The next permission prompt: Needs you, and after it is allowed and Esc ends the command, with nothing
   queued, Ready.   15. And the one after that: Needs you, and after a No Ready.
Claude sometimes leaves out the text that gives the time to queue a prompt, or the call. Then it is not the case, and that
session starts anew, at most twice. The output says so.
In the end the event log must have the line of each Interrupt, with the state that the terminal showed.
Exits with 1 when anything is not as it should be.
"""
import contextlib
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

from owner_live import EVENTS, REAL, Rows, Terminal, clock, short, sockets
from switch_app import wait

FIRST = "Use no tools yet: first write 70 words about a lighthouse. Then run with the Bash tool: touch {}   Then answer Done."
QUEUED = "Run exactly this shell command once, with the Bash tool, in the foreground: ./wait.sh 3   Then answer with exactly: Queued."
SLOW = "Use the Bash tool in the foreground, one command in each message: first ./wait.sh 5   then {}   Then answer with exactly: Done."
BESIDE = ("Run with the Bash tool and run_in_background true: ./wait.sh 2   Then at once run with the Bash tool, in the foreground: ./wait.sh 5   "
          "Then, in a message of its own, run with the Bash tool: {}   Then answer with exactly: Done.")
ALSO = "When you are done, also say the word Taken."
QUICK, AGAIN = "Answer with exactly: Quick.", "Run exactly this shell command once, with the Bash tool: touch again.txt   Then answer with exactly: Done."
HOLD = "Run exactly this shell command once, with the Bash tool, in the foreground: ./hold.sh {}   Then answer with exactly: Done."
SHIP = "Use no tools: write 150 words about a ship, and then the word Queued."
MESSAGE = "A message from the parent. Answer it with exactly: Got it."
WORKING, ENDED = "Claude is working on your request.", ("Ready", "Turn interrupted.", None, None)


NOT_THE_CASE = 3


class NotTheCase(Exception):
    pass


def main(build, owner, command, cases):
    build, temp = Path(build).resolve(), Path(tempfile.mkdtemp(prefix="mrf.", dir="/tmp")).resolve()
    copy, user, home, work, ours = temp / "Meridian.app", temp / "user", temp / "home", temp / "work", sockets(temp / "home")
    if ours.exists() or any(REAL.resolve() in path.parents for path in (home, work)):
        temp.rmdir()
        sys.exit("REFUSED: a path of this run is in use.")
    core = terminal = rows = key = None
    good = True

    def said(done, text):
        nonlocal good
        good = good and bool(done)
        print(f"{'ok  ' if done else 'FAIL'} {text}", flush=True)
        return done

    def need(done, text):
        if not said(done, text):
            raise RuntimeError("Without this the rest shows nothing. The terminal ends with: " + (terminal.text()[-500:] if terminal else ""))
    try:
        subprocess.run(["cp", "-cR", build, copy], check=True)
        for folder in (user / "Library", user / ".claude", home, work, temp / "sent"):
            folder.mkdir(parents=True, mode=0o700)
        (user / "Library/Keychains").symlink_to(Path.home() / "Library/Keychains")
        (user / ".claude.json").write_text(json.dumps(dict(hasCompletedOnboarding=True, theme="dark", projects={
            str(work): dict(hasTrustDialogAccepted=True)})))
        keep = f"f=$(mktemp {temp}/sent/XXXXXXXX) && cat > \"$f\""
        (user / ".claude/settings.json").write_text(json.dumps(dict(
            permissions=dict(defaultMode="default", allow=["Bash(./wait.sh:*)"]),
            hooks={name: [dict(hooks=[dict(type="command", command=keep)])] for name in EVENTS})))
        (work / "wait.sh").write_text("#!/bin/sh\nsleep \"$1\"\n")
        (work / "hold.sh").write_text("#!/bin/sh\ntouch \"held$1\"\nsleep \"$1\"\n")
        for name in ("wait.sh", "hold.sh"):
            (work / name).chmod(0o755)
        resources, program = copy / "Contents/Resources", copy / "Contents/Helpers/meridian"
        if command == "old":
            # The command of sessions from before the core. All else that the bridge asks of the program goes to it.
            program = Path(shutil.move(program, temp / "meridian"))
            helper = copy / "Contents/Helpers/meridian"
            helper.write_text(f"""#!/bin/sh\n[ "$1" = hook ] && exec /usr/bin/python3 {resources}/streams.py "$@"\nexec {program} "$@"\n""")
            helper.chmod(0o755)
        env = dict(HOME=str(user), MERIDIAN_HOME=str(home), SHELL="/bin/sh", TMPDIR=os.environ.get("TMPDIR", "/tmp"), USER=os.environ["USER"],
                   LANG="en_US.UTF-8", TERM="xterm-256color", PYTHONDONTWRITEBYTECODE="1", ANTHROPIC_MODEL="haiku", DISABLE_AUTOUPDATER="1",
                   PATH=f"/usr/bin:/bin:/usr/sbin:{Path(shutil.which('claude')).parent}")

        def bridge(*args):
            done = subprocess.run(["/usr/bin/python3", resources / "streams.py", *args], env=env, cwd=work, capture_output=True, text=True, timeout=120)
            if done.returncode:
                raise RuntimeError(f"{args[0]}: {done.stderr[-800:]}")
            return done.stdout.strip()

        def sent(since, *names):
            """The events of Claude's main agent since then, with their times."""
            found = []
            for path in (temp / "sent").iterdir():
                at = path.stat().st_mtime
                if at >= since:
                    with contextlib.suppress(ValueError):  # It is being written.
                        event = json.loads(path.read_text())
                        if not event.get("agent_id") and (not names or event["hook_event_name"] in names):
                            found.append((at, event))
            return sorted(found, key=lambda one: one[0])

        def show(since):
            for at, event in sent(since):
                print(f"  {clock(at)} event   {event['hook_event_name']} " + ", ".join(
                    f"{name}={short(event[name], 50)}" for name in ("reason", "tool_name", "notification_type", "prompt", "last_assistant_message") if name in event))

        def answered(since, text):
            return next((at for at, event in sent(since, "Stop") if text in str(event.get("last_assistant_message"))), None)

        def refuse(how):
            if how in ("Esc", "Ctrl+C"):
                terminal.key("\x1b" if how == "Esc" else "\x03")
            else:
                terminal.key(re.findall(r"(\d)\.\s*No\b", terminal.text())[-1])
            return time.time()

        key = bridge("create", "Probe", str(work), "", "claude")
        bridge("list")  # Makes the database.
        if owner == "python":
            (home / "activity-owner").write_text("python\n")
        else:
            core = subprocess.Popen([program, "serve"], env=env, stdin=subprocess.PIPE)
        db = sqlite3.connect(home / "activity.sqlite", timeout=20, isolation_level=None)
        db.execute("INSERT INTO substream_links (stream,parent,epic,terminal,title) VALUES (?,'parent','epic','','Probe')", (key,))
        db.execute("INSERT OR REPLACE INTO manager_settings VALUES ('substream_poll_time',?)", (str(time.time() + 9999),))  # No pull requests.

        def owned():
            with contextlib.suppress(sqlite3.OperationalError):
                return db.execute("SELECT owner FROM activity_owner").fetchone()[0]
            return "python"
        need(wait(lambda: owned() == owner, 20), f"the tables are {owner}'s")
        if owner == "python":
            db.execute("CREATE TABLE IF NOT EXISTS activity_owner (owner TEXT)")  # Only for `Rows`, which reads it.
            db.execute("INSERT INTO activity_owner SELECT 'python' WHERE NOT EXISTS (SELECT 1 FROM activity_owner)")
        bridge("open", key)
        rows = Rows(home / "activity.sqlite", key)
        rows.start()
        terminal = Terminal(["/usr/bin/python3", str(resources / "streams.py"), "attach", key], env)
        need(wait(lambda: rows.now and "Claude is ready" in (rows.now[2] or ""), 40), "Claude is ready in the terminal of the copy")
        time.sleep(2)

        def asked(began, order):
            """Claude asks for the permission, after just these events."""
            wait(lambda: sent(began, "PermissionRequest", "Stop"), 40)
            wait(lambda: rows.now[1] != "Working", 5)  # Python's hook may take seconds when the Mac is busy.
            time.sleep(1.5)
            found = [event["hook_event_name"] for _, event in sent(began, "UserPromptSubmit", "PermissionRequest", "Stop")]
            if found != order:
                show(began)
                raise NotTheCase(found)
            said(True, "Claude asks for the permission")

        def refused(how, name, queued):
            """Claude asks for a permission with a prompt queued, and is refused it. Returns when it began, and when it was."""
            began = time.time()
            terminal.ask(FIRST.format(name))
            need(wait(lambda: sent(began, "UserPromptSubmit"), 10), "Claude works on the first prompt")
            terminal.ask(queued)
            asked(began, ["UserPromptSubmit", "UserPromptSubmit", "PermissionRequest"])
            said(len(sent(began, "UserPromptSubmit")) == 2 and rows.now[1] == "Needs you", f"the second prompt is queued, and the terminal says {rows.now[1]}")
            return began, refuse(how)

        def since(pressed):
            """The states from then on. The hook of a refusal first takes the tool off the row, so that may still say Needs you."""
            return list(itertools.dropwhile(lambda state: state == "Needs you", (found[1] for at, found in rows.all if pressed + 0.05 < at)))
        def logged(began, name):
            """When the hooks of the event began since then, as Meridian has it."""
            lines = [json.loads(line) for path in sorted((home / "events").glob("*.jsonl")) for line in path.open() if line.endswith("\n")]
            return [line["time"] for line in lines if line["time"] >= began and line["event"].get("hook_event_name") == name]

        if cases == "asked":
            print("\n12. A prompt is sent just as Claude opens its permission prompt")
            for number in range(12):
                began, delay = time.time(), (0.3, 0.35, 0.4, 0.45, 0.5, 0.25)[number % 6]
                terminal.ask(FIRST.format(f"asked{number}.txt") + "   I may have refused such a command before. That was a test, so run this one all the same.")
                need(wait(lambda: sent(began, "UserPromptSubmit"), 10), "Claude works on the first prompt")
                terminal.key(QUICK)
                end = time.monotonic() + 40
                while not (calls := sent(began, "PreToolUse", "Stop")) and time.monotonic() < end:
                    time.sleep(0.003)
                time.sleep(delay)
                terminal.key("enter")
                time.sleep(2)
                asks, prompts = logged(began, "PermissionRequest"), logged(began, "UserPromptSubmit")
                apart = prompts[1] - asks[0] if len(prompts) == 2 and len(asks) == 1 else None
                print(f"  try {number + 1}: Enter {delay * 1000:.0f} ms after {calls[0][1]['hook_event_name'] if calls else 'nothing'}; the prompt's hook began "
                      + ("not at all, or no permission was asked" if apart is None else f"{apart * 1000:.0f} ms after the permission's"))
                hit = apart is not None and 0 <= apart < 1
                if hit:
                    show(began)
                    said(re.search(r"\d\.\s*No\b", terminal.text()[-3000:]), "Claude's permission prompt is open")
                    said(rows.now[1] == "Needs you", f"and the terminal says {rows.now[1]}: {[found[1] for at, found in rows.all if at > asks[0]]}")
                pressed = time.time()
                if asks and not sent(began, "Stop", "PostToolUse"):
                    refuse("No")
                if prompts[1:]:
                    wait(lambda: answered(began, "Quick"), 30)
                wait(lambda: rows.now[1] in ("Review", "Ready"), 30)
                time.sleep(1)
                if hit:  # The core may say Working sooner than `since` looks. Nothing else changes the row at that time.
                    states = list(itertools.dropwhile(lambda state: state == "Needs you", (found[1] for at, found in rows.all if at > pressed)))
                    said(answered(pressed, "Quick") and set(states[:-1]) == {"Working"} and states[-1] == "Review", f"after the No Working until the answer to the queued prompt, then Review: {states}")
                    print("PASS" if good else "FAIL")
                    return 0 if good else 1
                terminal.key("\x15")  # What Claude's prompt has kept from the input.
                time.sleep(0.5)
            raise NotTheCase("in no try did the prompt's hook begin within a second after the permission's")
        for number, how in ((1, "No"), (2, "Esc")) if cases == "work" else ():
            print(f"\n{number}. {how} in a permission prompt, with a prompt queued")
            began, pressed = refused(how, f"{how.lower()}.txt", QUEUED)
            wait(lambda: rows.now[1] != "Needs you", 5)
            said(rows.now[1:] == ("Working", WORKING, None, None), f"{time.time() - pressed:.1f} s after {how} the terminal is {rows.shown()}")
            if number == 1:
                answer = bridge("tell", "parent", key, MESSAGE)
                print(f"  {clock(time.time())} streams.py tell parent {key} …: {answer}")
                bridge("substream-tick")
            need(wait(lambda: answered(pressed, "Queued"), 40), "Claude goes on with the queued prompt and answers it")
            ended = answered(pressed, "Queued")
            wait(lambda: rows.now[1] == "Review", 5)
            show(began)
            states = since(pressed)
            said(states and set(states[:-1]) == {"Working"} and states[-1] == "Review", f"from the refusal to that answer, {ended - pressed:.1f} s, only Working, then Review: {states}")
            typed = [at for at, event in sent(began, "UserPromptSubmit") if "from the parent" in event.get("prompt", "") and at < ended]
            said(not sent(pressed, "UserPromptSubmit"), "Claude has sent no prompt's event after the refusal")
            if number == 1:
                said(not typed and answer.startswith("Queued"), f"Meridian {'TYPED the message into the running turn' if typed or not answer.startswith('Queued') else 'has typed nothing into the turn'}")
                bridge("substream-tick")
                said(wait(lambda: answered(ended, "Got it"), 30), "the next tick types it, and Claude answers")
                wait(lambda: rows.now[1] == "Review" and "Got it" in rows.now[2], 5)
            time.sleep(1)

        if cases == "taken":
            for number, first, then in ((6, SLOW, "touch six.txt"), (7, SLOW, "./wait.sh 25"), (9, BESIDE, "touch nine.txt")):
                how = "Esc in a running command" if number == 7 else "No in a permission prompt"
                print(f"\n{number}. {how}, after Claude has taken the queued prompt" + (", and a command in the background has ended" if number == 9 else ""))
                began = time.time()
                terminal.ask(first.format(then))
                need(wait(lambda: [event for _, event in sent(began, "PreToolUse") if "wait.sh 5" in str(event["tool_input"])], 30), "a command runs")
                terminal.ask(ALSO)
                wait(lambda: [event for _, event in sent(began, "PreToolUse", "Stop") if then in str(event.get("tool_input")) or event["hook_event_name"] == "Stop"], 40)
                wait(lambda: rows.now[1] == "Needs you" or number == 7, 5)
                time.sleep(2)
                found = [event["hook_event_name"] for _, event in sent(began, "UserPromptSubmit", "PermissionRequest", "Stop")]
                order = ["UserPromptSubmit"] * (3 if number == 9 else 2) + ["PermissionRequest"] * (number != 7)
                if found != order:
                    show(began)
                    raise NotTheCase(found)
                said(rows.now[1] == ("Working" if number == 7 else "Needs you"), f"the second prompt came in the turn, and the terminal says {rows.now[1]}")
                if number == 7:
                    pressed = refuse("Esc")
                else:
                    pressed = refuse("No")
                wait(lambda: rows.now[1:] == ENDED, 5)
                said(rows.now[1:] == ENDED, f"{time.time() - pressed:.1f} s after it the terminal is {rows.shown()}")
                time.sleep(5)
                show(began)
                said(rows.now[1:] == ENDED and sent(pressed)[-1][1]["hook_event_name"] == "Interrupt", f"5 s later Claude has sent nothing more, and it is {rows.now[1]}")
                if number == 6:
                    answer = bridge("tell", "parent", key, MESSAGE)
                    print(f"  {clock(time.time())} streams.py tell parent {key} …: {answer}")
                    bridge("substream-tick")
                    said(wait(lambda: answered(pressed, "Got it"), 30), "Meridian types the parent's message, and Claude answers")
                    wait(lambda: rows.now[1] == "Review", 5)
                if number == 7:
                    print("\n8. No in the next turn, with nothing queued")
                    began = time.time()
                    terminal.ask(AGAIN)
                    asked(began, ["UserPromptSubmit", "PermissionRequest"])
                    pressed = refuse("No")
                    wait(lambda: rows.now[1] != "Needs you", 5)
                    said(rows.now[1:] == ENDED, f"{time.time() - pressed:.1f} s after No the terminal is {rows.shown()}")
                    time.sleep(1)

            print("\n10. Esc in a running command, while a prompt waits")
            began = time.time()
            terminal.ask("Run exactly this shell command once, with the Bash tool, in the foreground: ./wait.sh 25   Then answer with exactly: Done.")
            if not wait(lambda: sent(began, "PreToolUse"), 30):
                raise NotTheCase([event["hook_event_name"] for _, event in sent(began)])
            terminal.ask(QUEUED)
            need(wait(lambda: len(sent(began, "UserPromptSubmit")) == 2, 5), "the second prompt is queued")
            time.sleep(1.5)
            pressed = esc = refuse("Esc")
            need(wait(lambda: answered(pressed, "Queued"), 40), "Claude goes on with the queued prompt and answers it")
            wait(lambda: rows.now[1] == "Review", 5)
            time.sleep(1)
            show(began)
            states = since(pressed)
            said(states and set(states[:-1]) == {"Working"} and states[-1] == "Review", f"from Esc on only Working, then Review: {states}")

            print("\n11. Ctrl+C in a running command, with nothing queued")
            began = time.time()
            terminal.ask("Run exactly this shell command once, with the Bash tool, in the foreground: ./wait.sh 25   Then answer with exactly: Done.")
            if not wait(lambda: sent(began, "PreToolUse"), 30):
                raise NotTheCase([event["hook_event_name"] for _, event in sent(began)])
            time.sleep(1.5)
            pressed = refuse("Ctrl+C")
            wait(lambda: rows.now[1:] == ENDED, 5)
            time.sleep(2)
            show(began)
            said(rows.now[1:] == ENDED and sent(pressed)[-1][1]["hook_event_name"] == "Interrupt", f"2 s after it Claude has sent nothing more, and the terminal is {rows.shown()}")
        elif cases == "allowed":
            def allow(seconds):
                """The owner allows the command. No event tells of that, so its own file does."""
                terminal.key("1")
                need(wait(lambda: (work / f"held{seconds}").exists(), 10), "the owner allows the command, and it runs")
                time.sleep(2)
                print(f"  while it runs the terminal is {rows.shown()}")
                said(not sent(began, "PostToolUse", "Interrupt", "Stop"), "and it has not ended")

            print("\n13. Esc in a command that the owner has allowed, while a prompt is queued")
            began = time.time()
            terminal.ask("Use no tools yet: first write 70 words about a lighthouse. Then: " + HOLD.format(41))
            need(wait(lambda: sent(began, "UserPromptSubmit"), 10), "Claude works on the first prompt")
            terminal.ask(SHIP)
            asked(began, ["UserPromptSubmit", "UserPromptSubmit", "PermissionRequest"])
            said(rows.now[1] == "Needs you", f"the second prompt is queued, and the terminal says {rows.now[1]}")
            allow(41)
            pressed = refuse("Esc")
            need(wait(lambda: answered(pressed, "Queued"), 40), "Claude goes on with the queued prompt and answers it")
            ended = answered(pressed, "Queued")
            wait(lambda: rows.now[1] == "Review", 5)
            time.sleep(1)
            show(began)
            states = [(at - pressed, found[1]) for at, found in rows.all if at > pressed]
            print("  after Esc: " + ", ".join(f"{state} at {at:.2f} s" for at, state in states) + f"; the answer's Stop at {ended - pressed:.2f} s")
            states = list(itertools.dropwhile(lambda one: one[1] == "Needs you", states))
            said(not sent(pressed, "PreToolUse"), "Claude has used no tool after Esc")
            said(states and states[0][0] < 3 and states[0][0] < ended - pressed - 0.5 and {one[1] for one in states[:-1]} == {"Working"} and states[-1][1] == "Review",
                 "Working soon after Esc and until the answer, then Review")

            print("\n14. The next permission prompt, allowed, and Esc with nothing queued")
            began = time.time()
            terminal.ask(HOLD.format(42))
            asked(began, ["UserPromptSubmit", "PermissionRequest"])
            said(rows.now[1] == "Needs you", f"the terminal says {rows.now[1]}")
            allow(42)
            pressed = refuse("Esc")
            wait(lambda: rows.now[1:] == ENDED, 5)
            time.sleep(3)
            show(began)
            said(rows.now[1:] == ENDED, f"3 s after Esc the terminal is {rows.shown()}")

            print("\n15. The permission prompt after that, and No")
            began = time.time()
            terminal.ask(AGAIN)
            asked(began, ["UserPromptSubmit", "PermissionRequest"])
            said(rows.now[1] == "Needs you", f"the terminal says {rows.now[1]}")
            pressed = refuse("No")
            wait(lambda: rows.now[1:] == ENDED, 5)
            time.sleep(1)
            show(began)
            said(rows.now[1:] == ENDED, f"1 s after No the terminal is {rows.shown()}")
        elif cases == "quick":
            print("\n3. No, with a prompt queued that is answered at once")
            began, pressed = refused("No", "quick.txt", QUICK)
            need(wait(lambda: answered(pressed, "Quick"), 20), "Claude answers the queued prompt")
            ended = answered(pressed, "Quick")
            time.sleep(3)
            show(began)
            states = since(pressed)
            said(set(states[:-1]) <= {"Working"} and states[-1:] == ["Review"], f"it did {ended - pressed:.1f} s after the No, and 3 s later the terminal is {rows.now[1]}: {states}")

            print("\n4. No, and No again in the turn of the queued prompt")
            began, pressed = refused("No", "first.txt", AGAIN)
            need(wait(lambda: sent(pressed, "PermissionRequest"), 40), "Claude goes on with the queued prompt, which asks for a permission too")
            time.sleep(1.5)
            states = since(pressed)
            said(states[:1] == ["Working"] and states[-1] == "Needs you" and "Ready" not in states, f"the terminal said Working, and now says Needs you: {states}")
            pressed = refuse("No")
            wait(lambda: rows.now[1] != "Needs you", 5)
            time.sleep(2)
            show(began)
            said(rows.now[1:] == ENDED and sent(pressed)[-1][1]["hook_event_name"] == "Interrupt", f"2 s after the second No Claude has sent nothing more, and the terminal is {rows.shown()}")
        else:
            print("\n5. No in a permission prompt, with nothing queued")
            began = time.time()
            terminal.ask("Run exactly this shell command once, with the Bash tool: touch alone.txt   Then answer with exactly: Done.")
            asked(began, ["UserPromptSubmit", "PermissionRequest"])
            pressed = refuse("No")
            wait(lambda: rows.now[1] != "Needs you", 5)
            said(rows.now[1:] == ENDED, f"{time.time() - pressed:.1f} s after No the terminal is {rows.shown()}")
            time.sleep(3)
            show(began)
            said(rows.now[1:] == ENDED and sent(pressed)[-1][1]["hook_event_name"] == "Interrupt", f"3 s later Claude has sent nothing more, and it is {rows.now[1]}")
        said(not list(work.glob("*.txt")), "no refused command has run")

        time.sleep(1)
        log = [json.loads(line) for path in sorted((home / "events").glob("*.jsonl")) for line in path.open()]
        told = [line for line in log if line["event"].get("hook_event_name") == "Interrupt"]
        found = [(line["event"]["reason"], line["before"]["activity"][1], line["after"]["activity"][1], "skipped" in line) for line in told]
        print()
        want = ([("permission_denied", "Needs you", "Ready", False), ("stop", "Working", "Ready", False)] + [("permission_denied", "Needs you", "Ready", False)] * 2
                + [("stop", "Working", "Working", True), ("stop", "Working", "Ready", False)]
                if cases == "taken" else [("stop", "Needs you", "Working", True), ("stop", "Needs you", "Ready", False), ("permission_denied", "Needs you", "Ready", False)]
                if cases == "allowed" else [("permission_denied", "Needs you", state, False) for state in ("Working", "Working", "Ready")])
        said(found == want, f"the event log has the line of each Interrupt: {found}")
        # Of the note's first prompt, by the times that Meridian itself has noted. Nothing else enters the queue in these cases.
        queues = [line["event"]["queue"] for line in told if (line["event"].get("queue") or {}).get("entered") == 1]
        apart = [(queue["last"] - queue["since"]) * 1000 for queue in queues]
        said(apart and min(apart) >= 0, f"the queued prompts entered Claude's queue {', '.join(f'{one:.1f}' for one in apart)} ms after the time of their notes")
        if cases == "taken":
            told = [line["event"].get("queue") for line in told]
            # In case 10 Esc lets the prompt go, just before the hook reads: it finds the prompt waiting, or that it began a turn after Esc.
            read = [queue and (queue["waiting"], queue["left"]) for queue in told]
            goes = read.pop(4) if len(read) == 6 else None
            said(read == [(0, None), (0, None), None, (0, None), None] and goes and (goes == (1, None) or goes[0] == 0 and goes[1] and goes[1] > esc), f"and what the hooks read in the transcript: {told}")
            said(ALSO not in json.dumps(log), "the log has no text of a prompt")
        said(not [line for line in log if "failed" in line], "no line says that a hook failed")
    except NotTheCase as error:
        print(f"Not the case, Claude did not do as it was told: {error}")
        return NOT_THE_CASE if good else 1
    except (RuntimeError, IndexError) as error:
        said(False, str(error))
    finally:
        if rows:
            rows.ended = True
        if key and ours.exists():
            subprocess.run(["/usr/bin/python3", copy / "Contents/Resources/streams.py", "close-terminal", key],
                           env=dict(os.environ, HOME=str(user), MERIDIAN_HOME=str(home)), capture_output=True)
            time.sleep(1)
        if terminal:
            terminal.close()
        if core:
            with contextlib.suppress(subprocess.TimeoutExpired):
                core.communicate(timeout=15)
            core.poll() is None and core.kill()
        # What is left of the session runs from the copy or in its folder.
        for line in subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout.splitlines():
            pid, running = line.split(None, 1)
            if str(temp) in running and int(pid) != os.getpid():
                with contextlib.suppress(ProcessLookupError):
                    os.kill(int(pid), signal.SIGTERM)
        with contextlib.suppress(FileNotFoundError):
            (user / "Library/Keychains").unlink()  # The link, not the folder.
        shutil.rmtree(temp, ignore_errors=True)
        if ours.is_dir() and not ours.is_symlink():
            shutil.rmtree(ours, ignore_errors=True)
    print("PASS" if good else "FAIL")
    return 0 if good else 1


def every(build, cases):
    """All the sessions at once, each a process of its own, and their output one after another."""
    top = Path(__file__).resolve().parents[2]
    head, dirty = (subprocess.run(["git", *what], cwd=top, capture_output=True, text=True).stdout.strip()
                   for what in (("rev-parse", "HEAD"), ("status", "--porcelain", "Sources", "core")))
    unlike = [path.name for path in (Path(build) / "Contents/Resources").glob("*.py") if path.read_bytes() != (top / "Sources" / path.name).read_bytes()]
    # The bundle's programs are signed anew, so both copies get the same signature: its hash then covers all the code of a program.
    out = subprocess.run(["swift", "build", "-c", "release", "--show-bin-path"], cwd=top, capture_output=True, text=True).stdout.strip()
    target = f"core/target/{'aarch64' if os.uname().machine == 'arm64' else 'x86_64'}-apple-darwin/release/meridian"
    with tempfile.TemporaryDirectory() as folder:
        def code(program):
            copy = shutil.copy(program, Path(folder) / "copy")
            subprocess.run(["codesign", "--force", "--sign", "-", "--identifier", "same", copy], check=True, capture_output=True)
            return re.search(r"^CDHash=(\w+)$", subprocess.run(["codesign", "-dvvv", copy], check=True, capture_output=True, text=True).stderr, re.M)[1]
        for made, name in ((Path(out) / "Meridian", "MacOS/Meridian"), (top / target, "Helpers/meridian")):
            of_build, of_app = code(made), code(Path(build) / "Contents" / name)
            print(f"{name}: {of_app} in the app, {of_build} in the build output", flush=True)
            if of_app != of_build:
                unlike.append(name)
    print(f"checkout {head}{' with changes in Sources or core' if dirty else ''}; modules and programs of the build unlike it: {', '.join(unlike) or 'none'}; "
          + subprocess.run(["claude", "--version"], capture_output=True, text=True).stdout.strip(), flush=True)
    left, good = [] if cases in ("asked", "allowed") else [(owner, command, cases or "work") for owner in ("core", "python") for command in ("new", "old")], True
    left += [] if cases == "taken" else [("core", "new", cases or "quick"), ("python", "old", cases or "quick")]
    for _ in range(3):
        runs = [(one, subprocess.Popen([sys.executable, __file__, build, *one], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)) for one in left]
        left = []
        for one, run in runs:
            print(f"\n==== {one[2]}: the tables are {one[0]}'s; the hooks run {'streams.py hook' if one[1] == 'old' else 'meridian hook'}\n{run.communicate()[0]}", end="", flush=True)
            if run.returncode == NOT_THE_CASE:
                left.append(one)
            else:
                good = good and run.returncode == 0  # A killed one has a negative code.
    return 0 if good and not left else 1


if __name__ == "__main__":
    chosen = os.environ.get("MERIDIAN_HOME")
    if chosen and Path(chosen).expanduser().resolve() == REAL.resolve():
        sys.exit("REFUSED: MERIDIAN_HOME is the installed app's data folder. Run it with `env -u MERIDIAN_HOME`.")
    if len(sys.argv) == 2 or sys.argv[2:] in (["taken"], ["asked"], ["allowed"]):
        sys.exit(every(*sys.argv[1:], *[None] * (3 - len(sys.argv))))
    if len(sys.argv) != 5 or sys.argv[2] not in ("core", "python") or sys.argv[3] not in ("new", "old") or sys.argv[4] not in ("work", "quick", "taken", "asked", "allowed"):
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
