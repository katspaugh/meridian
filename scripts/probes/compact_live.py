#!/usr/bin/env python3
"""A real Claude Code session in a terminal of a copied app compacts its context in the middle of a turn, and is stopped with
Esc. Does the terminal say what Claude does, and does Meridian type a message into the running turn?

Usage: env -u MERIDIAN_HOME compact_live.py BUILD_APP [core|python] [new|old]
       (BUILD_APP: build.sh's Meridian.app; old: the hooks run `streams.py hook`; Haiku, a minute and a half)

The copy is made as owner_live.py makes it, with its own HOME and data folder, and its own core, or with the file that keeps
the tables Python's. The app itself is not started: the workstream is made and opened by the copy's bridge, so Claude runs
under the copy's `meridian-host` with the settings that `streams.settings` writes for it. The workstream is a sub-workstream
here, and its parent's message goes the way of every such message: `streams.py tell`, and `substream-tick`, which the app
calls all the time. A second hook beside Meridian's keeps what Claude sends.

1. Esc in a running command, with nothing queued: Ready.   2. The same with a prompt queued: never Ready, and Claude answers.
3. A turn that reads files and runs a script in turns, in a context that is made small. At the first compaction the parent
   sends a message: it must wait, and the row must stay as it was. After the turn the next tick types it.
4. /compact between turns: Ready.   5. /clear: the hooks know only the first conversation, so the row stays as it is and
   the events of the next have no line, as before this change.

Every event that Claude sends must have one line in the event log; one that has none is printed. While the
tables are Python's, the SubagentStop of a side agent of Claude's own sometimes has none, before this change (0306f3f) too: Claude stops that
hook with SIGTERM after about 0.2 s.
Exits with 1 when anything is not as it should be.
"""
import collections
import contextlib
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time

from claude_interrupts import SMALL
from owner_live import EVENTS, REAL, Rows, Terminal, clock, short, sockets
from switch_app import wait

PARTS = 2  # Only the first is long: when the context fills up again and again, Claude gives up: “Autocompact is thrashing”.
WAIT = "Run exactly this shell command once, with the Bash tool, in the foreground: ./wait.sh {}   Then answer with exactly: Waited."
WORK = ("Do these steps in this order, each once and as one tool call in a message of its own, the next only after the one before: "
        + " ".join(f"Read part{n}.txt with the Read tool. Run ./wait.sh 4 with the Bash tool in the foreground." for n in range(1, PARTS + 1))
        + " Do not stop before the last step. Then answer with exactly: All read.")
MESSAGE = "A message from the parent. Answer it with exactly: Got it."


def main(build, owner="core", command="new"):
    chosen = os.environ.get("MERIDIAN_HOME")
    if chosen and Path(chosen).expanduser().resolve() == REAL.resolve():
        sys.exit("REFUSED: MERIDIAN_HOME is the installed app's data folder. Run it with `env -u MERIDIAN_HOME`.")
    build, temp = Path(build).resolve(), Path(tempfile.mkdtemp(prefix="mcl.", dir="/tmp")).resolve()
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
            hooks={name: [dict(hooks=[dict(type="command", command=keep)])] for name in EVENTS if name != "Notification"})))
        (work / "wait.sh").write_text("#!/bin/sh\nsleep \"$1\"\n")
        (work / "wait.sh").chmod(0o755)
        for n in range(1, PARTS + 1):
            (work / f"part{n}.txt").write_text("".join(
                f"Line {line} of part {n}: the keeper of light {line * 7919 % 9973} counted {line * 104729 % 99991} ships.\n" for line in range(330 if n == 1 else 10)))
        resources, program = copy / "Contents/Resources", copy / "Contents/Helpers/meridian"
        if command == "old":
            # The command of sessions from before the core. All else that the bridge asks of the program goes to it.
            program = Path(shutil.move(program, temp / "meridian"))
            helper = copy / "Contents/Helpers/meridian"
            helper.write_text(f"""#!/bin/sh\n[ "$1" = hook ] && exec /usr/bin/python3 {resources}/streams.py "$@"\nexec {program} "$@"\n""")
            helper.chmod(0o755)
        top = Path(__file__).resolve().parents[2]
        head, dirty = (subprocess.run(["git", *what], cwd=top, capture_output=True, text=True).stdout.strip()
                       for what in (("rev-parse", "HEAD"), ("status", "--porcelain")))
        unlike = [path.name for path in resources.glob("*.py") if path.read_bytes() != (top / "Sources" / path.name).read_bytes()]
        print(f"checkout {head}{' with changes' if dirty else ''}; modules of the build unlike it: {', '.join(unlike) or 'none'}; the tables are {owner}'s; "
              f"the hooks run {'streams.py hook' if command == 'old' else 'meridian hook'}")
        env = dict(HOME=str(user), MERIDIAN_HOME=str(home), SHELL="/bin/sh", TMPDIR=os.environ.get("TMPDIR", "/tmp"), USER=os.environ["USER"],
                   LANG="en_US.UTF-8", TERM="xterm-256color", PYTHONDONTWRITEBYTECODE="1", ANTHROPIC_MODEL="haiku", DISABLE_AUTOUPDATER="1",
                   PATH=f"/usr/bin:/bin:/usr/sbin:{Path(shutil.which('claude')).parent}", **SMALL)

        def bridge(*args):
            done = subprocess.run(["/usr/bin/python3", resources / "streams.py", *args], env=env, cwd=work, capture_output=True, text=True, timeout=120)
            if done.returncode:
                raise RuntimeError(f"{args[0]}: {done.stderr[-800:]}")
            return done.stdout.strip()

        def sent(since, *names):
            """The events that Claude has sent since then, with their times."""
            found = []
            for path in (temp / "sent").iterdir():
                if path.stat().st_mtime >= since:
                    with contextlib.suppress(ValueError):  # It is being written.
                        event = json.loads(path.read_text())
                        if not names or event["hook_event_name"] in names:
                            found.append((path.stat().st_mtime, event))
            return sorted(found, key=lambda one: one[0])

        def show(since):
            for at, event in sent(since):
                if not event.get("agent_id"):
                    print(f"  {clock(at)} event   {event['hook_event_name']} " + ", ".join(
                        f"{name}={short(event[name], 50)}" for name in ("source", "reason", "tool_name", "prompt", "last_assistant_message") if name in event))

        def states(since):
            return [found[1] for at, found in rows.all if at >= since]

        def called(began):
            return lambda: any("wait.sh" in str(event.get("tool_input")) for _, event in sent(began, "PreToolUse"))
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

        print("\n1. Esc in a running command")
        began = time.time()
        terminal.ask(WAIT.format(30))
        need(wait(called(began), 40), "Claude runs the command")
        time.sleep(1)
        pressed = time.time()
        terminal.key("\x1b")
        wait(lambda: rows.now[1] == "Ready", 6)
        show(began)
        said(rows.now[1:] == ("Ready", "Turn interrupted.", None, None), f"{time.time() - pressed:.1f} s after Esc the terminal is Ready: {rows.shown()}")

        print("\n2. Esc with a prompt queued")
        began = time.time()
        terminal.ask(WAIT.format(29))
        need(wait(called(began), 40), "Claude runs the command")
        terminal.ask("Answer with exactly: Queued.")
        time.sleep(1.5)
        pressed = time.time()
        terminal.key("\x1b")
        need(wait(lambda: any("Queued" in str(event.get("last_assistant_message")) for _, event in sent(pressed, "Stop")), 40), "Claude goes on with the prompt")
        wait(lambda: rows.now[1] == "Review", 5)
        show(began)
        said("Ready" not in states(pressed) and rows.now[1] == "Review", f"the terminal was never Ready before that answer: {states(pressed)}")

        print("\n3. A compaction in a turn")
        began = time.time()
        terminal.ask(WORK)
        need(wait(lambda: sent(began, "SessionStart"), 60), "Claude compacts its context")
        at, event = sent(began, "SessionStart")[0]
        before = [found for when, found in rows.all if when < at - 0.05][-1]
        said(event["source"] == "compact" and not sent(began, "Stop"), f"SessionStart says source={event['source']}, and the turn has not ended")
        wait(lambda: rows.now[1] == "Ready", 1)
        print(f"  {clock(time.time())} rows    {rows.shown()}")
        said(rows.now == before, "the row, its reason and the running tool are as they were")
        said(not wait(lambda: sent(at, "PostToolUse"), 0), "no tool has ended since")
        answer = bridge("tell", "parent", key, MESSAGE)
        print(f"  {clock(time.time())} streams.py tell parent {key} …: {answer}")
        bridge("substream-tick")
        need(wait(lambda: sent(began, "Stop"), 90), "the turn ends")
        ended, event = sent(began, "Stop")[0]
        said("All read" in event["last_assistant_message"], f"Claude has done what the turn was about, and answers: {short(event['last_assistant_message'])}")
        early = [clock(at) for at, event in sent(began, "UserPromptSubmit") if "from the parent" in event.get("prompt", "") and at < ended]
        said(not early and answer.startswith("Queued"), f"Meridian {'TYPED the message into the running turn at ' + early[0] if early else 'has typed nothing into the turn'}")
        said("Ready" not in states(began), f"the terminal was never Ready in the turn: {len(sent(began, 'SessionStart'))} compactions, states {states(began)}")
        if not early:
            wait(lambda: rows.now[1] == "Review", 5)
            bridge("substream-tick")
            said(wait(lambda: any("Got it" in str(event.get("last_assistant_message")) for _, event in sent(ended, "Stop")), 40), "the next tick types it, and Claude answers")
        time.sleep(1)
        show(began)

        print("\n4. /compact between turns")
        began = time.time()
        terminal.ask("/compact")
        need(wait(lambda: sent(began, "SessionStart"), 60), "Claude compacts its context")
        said(wait(lambda: rows.now[1:3] == ("Ready", "Claude is ready for a prompt."), 5), f"the terminal is Ready: {rows.shown()}")

        print("\n5. /clear")
        time.sleep(1)
        began, before = time.time(), rows.now
        terminal.ask("/clear")
        need(wait(lambda: sent(began, "SessionStart"), 30), "Claude starts a new conversation")
        time.sleep(1)
        said(rows.now == before, f"the row is as it was, as before this change: {rows.shown()}")
        terminal.ask("Answer with exactly: Cleared.")
        need(wait(lambda: any("Cleared" in str(event.get("last_assistant_message")) for _, event in sent(began, "Stop")), 30), "Claude answers in it")
        time.sleep(1)
        show(began)
        print(f"  {clock(time.time())} rows    {rows.shown()}")

        time.sleep(3)
        log = [json.loads(line) for path in sorted((home / "events").glob("*.jsonl")) for line in path.open()]
        log = [line for line in log if line["provider"] == "claude"]
        first = sent(0)[0][1]["session_id"]  # After /clear it is another conversation, whose events have no line.
        told = collections.Counter((line["event"]["hook_event_name"], line["event"].get("source"), line["event"].get("reason")) for line in log)
        came = collections.Counter((event["hook_event_name"], event.get("source") if event["hook_event_name"] == "SessionStart" else None,
                                    event.get("reason") if event["hook_event_name"] == "Interrupt" else None)
                                   for _, event in sent(0) if event["session_id"] == first)
        told = collections.Counter({what: count for what, count in told.items() if what[0] != "Notification"})  # Not kept by the probe's own hook.
        print()
        said(told == came, f"{sum(came.values())} events of Claude, {sum(told.values())} lines; "
             + ", ".join(f"{count} {name} {source or reason}" for (name, source, reason), count in sorted(told.items(), key=str) if source or reason))
        print("  of the conversation after /clear, without a line: " + ", ".join(
            f"{clock(at)} {event['hook_event_name']}" for at, event in sent(0) if event["session_id"] != first))
        if told != came:
            print("  missing", dict(came - told), "too many", dict(told - came))
            agents = {line["event"].get("agent_id") for line in log}
            for at, event in sent(0):
                if event.get("agent_id") and event["agent_id"] not in agents:
                    near = [f"{when - at:+.2f} s {other['hook_event_name']}" for when, other in sent(at - 1.5) if other is not event and when < at + 1.5]
                    print(f"  {clock(at)} {event['hook_event_name']} of a subagent has no line; near it: {', '.join(near)}")
        said(not [line for line in log if "failed" in line], "no line says that a hook failed")
    except RuntimeError as error:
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
            pid, command = line.split(None, 1)
            if str(temp) in command and int(pid) != os.getpid():
                with contextlib.suppress(ProcessLookupError):
                    os.kill(int(pid), signal.SIGTERM)
        with contextlib.suppress(FileNotFoundError):
            (user / "Library/Keychains").unlink()  # The link, not the folder.
        shutil.rmtree(temp, ignore_errors=True)
        if ours.is_dir() and not ours.is_symlink():
            shutil.rmtree(ours, ignore_errors=True)
    print("PASS" if good else "FAIL")
    return 0 if good else 1


if __name__ == "__main__":
    if not 2 <= len(sys.argv) <= 4 or sys.argv[2:3] not in ([], ["core"], ["python"]) or sys.argv[3:] not in ([], ["new"], ["old"]):
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
