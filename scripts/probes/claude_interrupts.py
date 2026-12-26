#!/usr/bin/env python3
"""What a real Claude Code sends when the owner says No or presses Esc, when it starts a session or compacts its context,
and whether it starts with Meridian's settings.

Usage: claude_interrupts.py [--claude PATH] CASE...     (Haiku; each case is a session of its own, three run at a time)

  no, esc            the answer to Claude's own permission prompt        yes      the other answer
  no-text            No, with a text for Claude (Tab)                    question Esc in a question of Claude's
  esc-tool, ctrl-c   in a running command                                esc-text while Claude writes
  queued-esc         Esc in a running command, with a prompt queued
  queued-no, queued-refuse   No, and Esc, in a permission prompt, with a prompt queued before it
  queued-slow        queued-no, with a hook that takes 4 seconds for the Interrupt: does Claude wait for it before it goes on?
  queued-two         queued-no with two prompts queued     queued-again   the queued prompt asks for a permission too: No again
  taken-no, taken-refuse     the same when Claude has taken that prompt into the running turn
  taken-idle         taken-no, and then a wait for the notification that Claude is idle, which takes more than a minute
  agent-no, agent-esc, front-no, front-esc   the prompt of a subagent, in the background and in the foreground
  queued-text, queued-ctrl-c   the same while Claude writes, and with Ctrl+C in a running command
  taken-esc          Esc after Claude has taken the queued prompt into the running turn
  background-esc     Esc in a running command, when one in the background has ended meanwhile
  idle, idle-background, idle-agent   Esc and then Ctrl+C when the turn is over, with nothing at work, with a command and with
                     a subagent in the background
  resume, clear      a session that is started again with --resume, and /clear between turns
  compact            /compact between turns        compact-queued   typed in a running turn
  compact-turn       Claude compacts its context by itself in a turn, which its settings make small for this
  agent-compact      the same in a subagent    prompt-compact   a prompt that is typed while /compact works
  compact-esc        /compact after Esc has ended a turn             esc-compact      Esc while /compact works
  starts             with the settings that `streams.settings` writes for this Claude, and with Interrupt whatever it is

Each session has a HOME and a folder of its own, with one link: to the folder of the login keychain, where Claude finds
its login. A hook keeps what Claude sends. Nothing of the user's or of Meridian's is read or written.
"""
import concurrent.futures
import contextlib
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import shutil
import signal
import struct
import sys
import tempfile
import termios
import threading
import time

EVENTS = ("SessionStart", "UserPromptSubmit", "PermissionRequest", "PermissionDenied", "PreToolUse", "Notification", "PostToolUse",
          "PostToolUseFailure", "PostToolBatch", "Stop", "StopFailure", "SubagentStart", "SubagentStop", "Interrupt", "PreCompact", "PostCompact", "SessionEnd")
SHOWN = ("tool_name", "agent_id", "source", "trigger", "reason", "via", "notification_type", "last_assistant_message")
KEYS = dict(down=b"\x1b[B", enter=b"\r", esc=b"\x1b", tab=b"\t", ctrl_c=b"\x03")
SMALL = dict(CLAUDE_CODE_AUTO_COMPACT_WINDOW="100000", CLAUDE_AUTOCOMPACT_PCT_OVERRIDE="60")  # So that a few files fill its context.
RUN = "Run exactly this shell command once, with the Bash tool, in the foreground: {}   Then answer with exactly: Done."
AGENT = ("Use the Agent tool once, subagent_type general-purpose, run_in_background {}, with this prompt: 'Run exactly this shell command "
         "once with the Bash tool: touch sub.txt  Then answer Done.'  Afterwards answer with exactly: Parent done.")


class Session:
    def __init__(self, claude, settings=None, more=None):
        self.temp = Path(tempfile.mkdtemp(prefix="intr.", dir="/tmp")).resolve()
        user, self.work, self.sent = self.temp / "user", self.temp / "work", self.temp / "sent"
        for folder in (user / "Library", user / ".claude", self.work, self.sent):
            folder.mkdir(parents=True, mode=0o700)
        (user / "Library/Keychains").symlink_to(Path.home() / "Library/Keychains")
        (user / ".claude.json").write_text(json.dumps(dict(hasCompletedOnboarding=True, theme="dark", projects={
            str(self.work): dict(hasTrustDialogAccepted=True)})))
        hook = self.temp / "hook.py"
        hook.write_text("import json, os, sys, time\nat = time.time()\nevent = dict(json.load(sys.stdin), at=at)\n"
                        f"open(f'{self.sent}/{{at}}-{{os.getpid()}}', 'w').write(json.dumps(event))\n"
                        f"if event['hook_event_name'] == 'Interrupt' and os.path.exists('{self.temp}/slow'):\n    time.sleep(4)\n"
                        f"    open('{self.temp}/slow', 'w').write(str(time.time()))\n")
        names = EVENTS if settings is None else ("SessionStart",)
        kept = dict(hooks={name: [dict(hooks=[dict(type="command", command=f"/usr/bin/python3 {hook}")])] for name in names})
        allow = dict(permissions=dict(defaultMode="default", allow=["Bash(sleep:*)"]))
        (user / ".claude/settings.json").write_text(json.dumps(dict(allow, **kept) if settings else allow))
        self.claude, self.args = claude, ["--settings", settings or json.dumps(kept)]
        self.env = dict(HOME=str(user), MERIDIAN_HOME=str(self.temp / "home"), SHELL="/bin/sh", USER=os.environ["USER"], LANG="en_US.UTF-8",
                   TERM="xterm-256color", PATH="/usr/bin:/bin:/usr/sbin", TMPDIR=os.environ.get("TMPDIR", "/tmp"),
                   ANTHROPIC_MODEL="haiku", DISABLE_AUTOUPDATER="1", **more or {})
        self.start()

    def start(self, *more):
        self.data = b""
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.chdir(self.work)
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 130, 0, 0))
            os.execve(self.claude, [self.claude, *self.args, *more], self.env)
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        with contextlib.suppress(OSError):
            while data := os.read(self.fd, 65536):
                self.data += data

    def text(self):
        data = re.sub(rb"\x1b\[\d*[CG]", b" ", self.data)
        data = re.sub(rb"\x1b\[\d*;?\d*H|\x1b\[\d*[ABEF]", b"\n", data)
        return re.sub(rb"\x1b\[[0-9;?<>=:]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[=>78]|\r", b"",
                      data).decode(errors="replace")

    def events(self):
        found = []
        for path in self.sent.iterdir():
            with contextlib.suppress(ValueError):  # It is being written.
                found.append(json.loads(path.read_text()))
        return sorted(found, key=lambda event: event["at"])

    def has(self, name, seconds=60, **fields):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if any(event["hook_event_name"] == name and all(value(event.get(key)) if callable(value) else event.get(key) == value for key, value in fields.items()) for event in self.events()):
                return True
            time.sleep(0.05)
        return False

    def need(self, *args, **fields):
        if not self.has(*args, **fields):
            raise RuntimeError(f"no {args[0]}; the terminal ends with: {self.text()[-600:]}")

    def key(self, key):
        os.write(self.fd, KEYS.get(key, key.encode()))

    def ask(self, prompt):
        os.write(self.fd, prompt.encode())
        time.sleep(1.2)
        self.key("enter")

    def held(self, prompt=RUN.format("touch a.txt"), wait=2):
        self.ask(prompt)
        self.need("PermissionRequest")
        time.sleep(wait)

    def no(self):
        self.key(re.findall(r"(\d)\.\s*No\b", self.text())[-1])

    def kill(self):
        with contextlib.suppress(ProcessLookupError):
            os.kill(self.pid, signal.SIGKILL)
        os.waitpid(self.pid, 0)
        os.close(self.fd)

    def close(self):
        self.kill()
        (self.temp / "user/Library/Keychains").unlink()  # The link, not the folder.
        shutil.rmtree(self.temp, ignore_errors=True)


def play(it, case):
    """Do what the case says, up to the last event that can follow."""
    if case in ("no", "esc", "yes", "no-text"):
        it.held()
        if case == "no-text":
            for key in ("down", "down", "down", "tab", "do not do it, just answer Fine", "enter"):
                it.key(key)
                time.sleep(0.5)
        elif case == "no":
            it.no()
        else:
            it.key("1" if case == "yes" else "esc")
        it.has("Stop", 20 if case in ("yes", "no-text") else 6)
    elif case == "question":
        it.ask("Ask me with the AskUserQuestion tool which colour I like: red or blue.")
        it.need("PreToolUse", tool_name="AskUserQuestion")
        time.sleep(6)
        it.key("esc")
        time.sleep(5)
    elif case in ("esc-tool", "ctrl-c", "esc-text", "queued-esc", "queued-text", "queued-ctrl-c"):
        it.ask("Write a story of 900 words about a lighthouse. Use no tools." if case.endswith("-text") else RUN.format("sleep 15"))
        it.need("UserPromptSubmit" if case.endswith("-text") else "PreToolUse")
        time.sleep(3)
        if case.startswith("queued-"):
            it.ask("Answer with exactly: Queued.")
            time.sleep(1.5)
        it.key("ctrl_c" if case.endswith("ctrl-c") else "esc")
        it.has("Stop", 20 if case.startswith("queued-") else 5)
    elif case in ("resume", "clear", "compact", "esc-compact"):
        it.ask("Answer with exactly: First.")
        it.need("Stop")
        time.sleep(2)
        if case == "resume":
            it.kill()
            it.start("--resume", it.events()[0]["session_id"])
        else:
            it.ask("/clear" if case == "clear" else "/compact")
        if case == "esc-compact":
            it.need("PreCompact")
            time.sleep(1)
            it.key("esc")
            time.sleep(5)
        else:
            it.need("SessionStart", 90, source=case)
            time.sleep(8)  # What follows without a prompt.
        it.ask("Answer with exactly: Second.")
        it.has("Stop", 30, last_assistant_message="Second.")
    elif case == "taken-esc":
        it.ask(RUN.format("sleep 6"))
        it.need("PreToolUse")
        time.sleep(1)
        it.ask("Then also run with the Bash tool, in the foreground: sleep 25")
        it.need("PreToolUse", 40, tool_input=lambda data: "25" in str(data))
        time.sleep(2)
        it.key("esc")
        it.has("Stop", 12)
    elif case == "background-esc":
        it.ask("Run with the Bash tool and run_in_background true: sleep 7   Then at once run with the Bash tool in the foreground: sleep 40   "
               "Then answer with exactly: Done.")
        it.need("PreToolUse", 40, tool_input=lambda data: "40" in str(data))
        time.sleep(12)
        it.key("esc")
        it.has("Stop", 15)
    elif case.startswith("idle"):
        it.ask({"idle": "Answer with exactly: First.",
                "idle-background": "Run with the Bash tool and run_in_background true: sleep 40   Do not wait for it. Answer at once with exactly: First.",
                "idle-agent": "Use the Agent tool once, subagent_type general-purpose, run_in_background true, with this prompt: 'Run with the Bash tool "
                              "in the foreground: sleep 25  Then answer Done.'  Do not wait for it. Answer at once with exactly: First."}[case])
        it.need("Stop")
        time.sleep(3)
        for key in ("esc", "esc", "ctrl_c"):
            it.key(key)
            time.sleep(3)
    elif case == "prompt-compact":
        it.ask("Answer with exactly: First.")
        it.need("Stop")
        time.sleep(2)
        it.ask("/compact")
        it.need("PreCompact")
        it.ask("Answer with exactly: Second.")
        it.has("Stop", 40, last_assistant_message="Second.")
    elif case == "compact-queued":
        it.ask(RUN.format("sleep 12"))
        it.need("PreToolUse")
        time.sleep(2)
        it.ask("/compact")
        it.need("SessionStart", 90, source="compact")
        time.sleep(8)
    elif case == "compact-esc":
        it.ask(RUN.format("sleep 15"))
        it.need("PreToolUse")
        time.sleep(3)
        it.key("esc")
        time.sleep(3)
        it.ask("/compact")
        it.need("SessionStart", 90, source="compact")
        time.sleep(8)
    elif case in ("compact-turn", "agent-compact"):
        for number in range(1, 7):
            (it.work / f"part{number}.txt").write_text("".join(
                f"Line {line} of part {number}: the keeper of light {line * 7919 % 9973} counted {line * 104729 % 99991} ships.\n" for line in range(260)))
        read = ("Read part1.txt, part2.txt, part3.txt, part4.txt, part5.txt and part6.txt with the Read tool, one after another: each in a "
                "message of its own, the next only after the one before. Then answer with exactly: All read.")
        it.ask(read if case == "compact-turn" else f"Use the Agent tool once, subagent_type general-purpose, with this prompt: '{read}'  "
               "Then answer with exactly: Parent done.")
        it.need("Stop", 70, last_assistant_message=lambda text: ("All read" if case == "compact-turn" else "Parent done") in str(text))
    elif case in ("taken-no", "taken-refuse", "taken-idle"):
        it.ask("Use the Bash tool in the foreground, one command in each message: first sleep 6, then touch a.txt. Then answer with exactly: Done.")
        it.need("PreToolUse")
        time.sleep(1)
        it.held("When you are done, also say the word Taken.", 1.5)
        it.key("esc") if case == "taken-refuse" else it.no()
        it.has("Stop", 15) if case != "taken-idle" else it.has("Notification", 80, notification_type="idle_prompt")
    elif case in ("queued-two", "queued-again"):
        it.ask("Use no tools yet: first write 150 words about a lighthouse. Then run with the Bash tool: touch a.txt   Then answer Done.")
        it.need("UserPromptSubmit")
        time.sleep(1)
        if case == "queued-two":
            it.ask("Run with the Bash tool, in the foreground: sleep 4   Then answer with exactly: One.")
            it.held("Then answer with exactly: Two.", 1.5)
        else:
            it.held(RUN.format("touch b.txt"), 1.5)
        it.no()
        if case == "queued-two":
            time.sleep(15)
        else:
            it.need("PermissionRequest", 30, tool_input=lambda data: "b.txt" in str(data))
            time.sleep(1.5)
            it.no()
            time.sleep(8)
    elif case in ("queued-no", "queued-refuse", "queued-slow"):
        if case == "queued-slow":
            (it.temp / "slow").touch()
        it.ask("Use no tools yet: first write 120 words about a lighthouse. Then run with the Bash tool: touch a.txt   Then answer Done.")
        it.need("UserPromptSubmit")
        time.sleep(1)
        it.held("Then answer with exactly: Queued.", 1.5)
        it.key("esc") if case == "queued-refuse" else it.no()
        it.has("Stop", 15)
        if case == "queued-slow":
            time.sleep(5)
    elif case.startswith(("agent-", "front-")):
        it.held(AGENT.format("true" if case.startswith("agent-") else "false"))
        it.no() if case.endswith("-no") else it.key("esc")
        it.has("SubagentStop", 20)
        time.sleep(5)
    else:
        raise RuntimeError("no such case")
    time.sleep(1)


def run(claude, case):
    more = dict(SMALL if "compact" in case else {}, CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1") if case.startswith(("front-", "agent-c")) else SMALL if case == "compact-turn" else None
    it, out = Session(claude, more=more), [f"\n== {case}"]
    try:
        it.need("SessionStart", 40)
        time.sleep(2)
        play(it, case)
    except (RuntimeError, IndexError) as error:
        out.append(f"  FAIL {error!r}")
    finally:
        first, sessions = None, []
        for event in it.events():
            first = first or event["at"]
            if event["session_id"] not in sessions:
                sessions.append(event["session_id"])
            fields = ", ".join(f"{name}={' '.join(str(event[name]).split())[:50]}" for name in SHOWN if name in event)
            out.append(f"  {event['at'] - first:7.3f} {event['hook_event_name']:18} session {sessions.index(event['session_id']) + 1} {fields}")
        if case == "queued-slow" and first:
            ended = (it.temp / "slow").read_text()
            out.append(f"  {float(ended) - first:7.3f} the hook of the Interrupt has ended" if ended else "  the hook of the Interrupt never came to its end")
        it.close()
    return "\n".join(out)


def starts(claude):
    home = tempfile.mkdtemp(prefix="intr.", dir="/tmp")
    os.environ["MERIDIAN_HOME"] = home  # Before the bridge is imported: it takes its folder from there.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "Sources"))
    import streams
    knows, out = streams.reports_interrupts(claude, dict(os.environ)), ["\n== starts"]
    for title, asked in ((f"as Meridian starts it (Interrupt asked for: {knows})", knows), ("with Interrupt whatever it is", True)):
        it = Session(claude, streams.settings("probe", "probe", interrupts=asked))
        try:
            started = it.has("SessionStart", 12)
            warning = " ".join(line.strip() for line in it.text().splitlines() if re.search(r"Settings Warning|Unknown hook event|Continue\b", line))
            out.append(f"  {title}: {'the session starts' if started else 'NO session'}; warning: {warning[:200] or 'none'}")
        finally:
            it.close()
    shutil.rmtree(home, ignore_errors=True)
    return "\n".join(out)


if __name__ == "__main__":
    args = sys.argv[1:]
    path = args.pop(args.index("--claude") + 1) if "--claude" in args else shutil.which("claude")
    cases = [case for case in args if case != "--claude"]
    if not cases or not path:
        sys.exit(__doc__)
    print(os.popen(f"'{path}' --version").read().strip())
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        for result in pool.map(lambda case: starts(path) if case == "starts" else run(path, case), cases):
            print(result, flush=True)
