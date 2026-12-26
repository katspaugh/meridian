#!/usr/bin/env python3
"""Real Codex, Antigravity, OpenCode and a shell in terminals of a copied app, with the core as the owner of agent
activity. Every change of a terminal's rows and what the sidebar's list says are printed at each step.

Usage: env -u MERIDIAN_HOME agents_live.py BUILD_APP [codex] [agy] [opencode] [shell]     (all four; about 5 minutes)

The copy is made as owner_live.py makes it, with its own bundle ID, HOME, data folder and sockets. The four run at the
same time, each in a workstream of its own that the copy's bridge makes and opens as the app does. For each agent:

1. it is opened, and asked something small;      2. it needs a permission, which is given by a key in its terminal;
3. while all of them work, the core is killed once. The app is held for a few seconds, so that hooks come while there is
   no core (`meridian` then stands in for each command, see core_client.ask), and then starts it again;
4. it is quit by its own command, which leaves a shell, and the shell is ended, which closes the terminal;
5. it is opened again in a new terminal of the workstream, and asked;
6. it is opened again in the same terminal. A terminal that was closed never is, so its host is stopped first, as a
   restart of the Mac does. The program resumes its conversation, and its next turn ends with an error (Antigravity: its
   network is cut; OpenCode: the stand-in refuses). Codex waits for the network and keeps the model of a conversation, so
   it answers there, and the error comes in one more new terminal, whose model does not exist.

What an agent has sent is told by a witness of the probe: a second hook beside Meridian's in Antigravity, and a second
plugin in OpenCode. The witness of OpenCode sees the program's own events, and `told` says again what Meridian's plugin
makes of them. Codex has no hooks and is asked by Meridian every second; its witness is its own file of the session.
Each terminal's events must be the lines of the log, in the same order and at the same time. Triggers in the copy's
database keep each line of core_log under its id, and the file must hold exactly these texts. The two tables cannot hold
an id twice, so the lines are what shows a doubled event.

HOME is a folder of the probe. Codex and Antigravity find their logins through a link to the user's file, only when they
are tested, and nothing logs in: `open` is a program of the probe, so that no browser starts, and no key is pressed on a
page that asks for a login or a consent. Antigravity's first pages count as done only when they are for the user.
OpenCode has no login: the program is real, and the model behind it is a stand-in of the probe on this Mac.

It refuses to run on the installed app's folder and stops only what it started. Times are UTC. Exits with 1 when anything
is not as it should be, and with 2 when a program could not be tested.
"""
import collections
import contextlib
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

from owner_live import REAL, Terminal, clock, short, sockets
from switch_app import WRAPPER, compared, wait

HERE = Path(__file__).resolve().parent
NAMES = dict(codex="Codex", agy="Antigravity", opencode="OpenCode", shell="A shell")
STEPS = dict(codex=20, agy=8, opencode=20)
# Seconds for which the app is held after the kill. It starts a core once a minute at most (CoreProcess.interval): at once
# when the last start is longer ago, and then no hook would come in between.
HELD_FOR = 9
FIRST = "Run nothing. Answer with exactly: First done."
HELD = "Run exactly this shell command once: echo linear-ask > held.txt   Then answer with exactly: Third done."
ASK = "Run exactly this shell command once: touch asked.txt   Then answer with exactly: Second done."
WORK = ("Run the script ./step.sh STEPS times: ./step.sh 1, then ./step.sh 2, and so on up to ./step.sh STEPS. Each run is a "
        "tool call of its own, with nothing else in it. Start the next one only when the one before has ended. Then answer "
        "with exactly: All steps done.")
WORKING = "Start the next one only when the one before has ended."
AGAIN = "Run nothing. Answer with exactly: Fourth done."
LOST = "Run nothing. Answer with exactly: Fifth done."
ERROR = dict(codex="probe-no-such-model", agy="request failed", opencode="The stand-in refuses this prompt.")
LOGINS = dict(codex=".codex/auth.json", agy=".gemini/antigravity-cli/antigravity-oauth-token-unified")
SKEW = 5  # Seconds between a witness and the line of the same event.
NEVER = r"Terms of Service|Data Use|user_code=|Enter code:|Sign in with|Select login method|not logged in"
AUDIT = """
CREATE TABLE seen (n INTEGER PRIMARY KEY, terminal TEXT, session TEXT, state TEXT, detail TEXT);
CREATE TRIGGER seen_new AFTER INSERT ON activity BEGIN INSERT INTO seen (terminal,session,state,detail) VALUES (NEW.id,NEW.session,NEW.state,NEW.detail); END;
CREATE TRIGGER seen_old AFTER UPDATE ON activity BEGIN INSERT INTO seen (terminal,session,state,detail) VALUES (NEW.id,NEW.session,NEW.state,NEW.detail); END;
CREATE TABLE logged (n INTEGER PRIMARY KEY, id TEXT, line TEXT);
CREATE TRIGGER logged_new AFTER INSERT ON core_log BEGIN INSERT INTO logged (id,line) VALUES (NEW.id,NEW.line); END;
CREATE TRIGGER logged_end AFTER UPDATE ON core_log WHEN NEW.line IS NOT NULL AND NEW.id IS NOT NULL BEGIN UPDATE logged SET line=NEW.line WHERE id=NEW.id; END;
CREATE TABLE applied (n INTEGER PRIMARY KEY, id TEXT, whole INTEGER);
CREATE TRIGGER applied_new AFTER INSERT ON core_applied BEGIN INSERT INTO applied (id,whole) VALUES (NEW.id,NEW.whole); END;
"""
# The same events as Meridian's plugin asks for, written down as they come.
RECORDER = """import { appendFileSync } from "node:fs"
const types = ["session.inbox.enqueued", "session.execution.started", "session.step.started", "session.text.ended",
  "session.execution.succeeded", "session.execution.failed", "session.execution.interrupted", "permission.asked",
  "permission.replied", "form.created", "form.replied", "form.cancelled"]
export default { id: "probe-recorder", async setup(ctx) {
  const controller = new AbortController()
  void (async () => {
    for await (const { type, data } of ctx.event.subscribe({ types, signal: controller.signal }))
      appendFileSync(process.env.PROBE_SENT, JSON.stringify({ at: Date.now() / 1000, terminal: process.env.MERIDIAN_TERMINAL,
        mine: (data.sessionID ?? data.form?.sessionID) === process.env.MERIDIAN_OC_SESSION, type, data }) + "\\n")
  })().catch(() => {})
  return () => controller.abort()
} }
"""


class Model(http.server.BaseHTTPRequestHandler):
    """Answers OpenCode as a model would that does what the prompts of this file say."""
    def log_message(self, *args):
        pass

    def do_POST(self):
        asked = json.loads(self.rfile.read(int(self.headers["content-length"])))
        turns = [turn for turn in asked["messages"] if turn["role"] != "system"]
        last = max(number for number, turn in enumerate(turns) if turn["role"] == "user")
        prompt, ran = json.dumps(turns[last]["content"]), sum(1 for turn in turns[last:] if turn["role"] == "tool")
        shell = next((tool["function"]["name"] for tool in asked.get("tools") or [] if tool["function"]["name"] in ("shell", "bash")), None)
        if shell and LOST in prompt:
            text = json.dumps(dict(error=dict(message="The stand-in refuses this prompt.", type="invalid_request_error"))).encode()
            self.send_response(400)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)
            return
        command = "touch asked.txt" if ASK in prompt and not ran else f"./step.sh {ran + 1}" if WORKING in prompt and ran < STEPS["opencode"] else None
        time.sleep(2 if WORKING in prompt else 1)
        if shell and command:
            said, why = dict(tool_calls=[dict(index=0, id=f"call_{time.time_ns()}", type="function", function=dict(
                name=shell, arguments=json.dumps(dict(command=command, description="a step of the probe"))))]), "tool_calls"
        else:
            said, why = dict(content=(re.findall(r"answer with exactly: ([\w ]+\.)", prompt, re.I) or ["A title."])[-1]), "stop"
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for delta, end in ((dict(said, role="assistant"), None), ({}, why)):
            self.wfile.write(b"data: " + json.dumps(dict(id="probe", object="chat.completion.chunk", created=int(time.time()), model="stand-in",
                                                         choices=[dict(index=0, delta=delta, finish_reason=end)])).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


class Network(socketserver.ThreadingTCPServer):
    """Antigravity's way out: a proxy that passes its encrypted connections on, until it is cut."""
    daemon_threads = allow_reuse_address = True
    cut, open = False, set()

    class RequestHandlerClass(socketserver.StreamRequestHandler):
        def handle(self):
            head = [line.decode() for line in iter(self.rfile.readline, b"\r\n") if line]
            if self.server.cut or not head or not head[0].startswith("CONNECT "):
                return
            host, port = head[0].split()[1].rsplit(":", 1)
            with contextlib.suppress(OSError), socket.create_connection((host, int(port)), 20) as far:
                far.settimeout(None)
                self.server.open |= {far, self.connection}
                self.wfile.write(b"HTTP/1.1 200 OK\r\n\r\n")
                threading.Thread(target=self.copy, args=(far, self.connection), daemon=True).start()
                self.copy(self.connection, far)

        @staticmethod
        def copy(one, other):
            with contextlib.suppress(OSError):
                while data := one.recv(65536):
                    other.sendall(data)
            for end in (one, other):
                with contextlib.suppress(OSError):
                    end.shutdown(socket.SHUT_RDWR)

    def handle_error(self, request, address):
        pass

    def stop(self):
        self.cut = True
        for end in list(self.open):
            with contextlib.suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)


class Agent(threading.Thread):
    """One program's steps. What it prints is kept until all have ended."""
    def __init__(self, probe, provider):
        super().__init__()
        self.probe, self.provider, self.out, self.good, self.key, self.keys = probe, provider, [], True, None, []
        self.terminal, self.error, self.table, self.work = None, None, [], probe.temp / "work" / provider

    def say(self, text):
        self.out.append(text)

    def said(self, done, text):
        self.good = self.good and bool(done)
        self.say(f"{'ok  ' if done else 'FAIL'} {text}")
        return done

    def need(self, done, text):
        if not self.said(done, text):
            left = [short(line, 150) for line in self.terminal.text().splitlines() if line.strip()][-12:] if self.terminal else []
            raise RuntimeError("\n".join([f"stopped here: {text}", *("    | " + line for line in left)]))

    def row(self):
        return self.probe.rows.get(self.key, (None, None, None, None))

    def at(self, what, state=None, detail="", failed=False, live=True):
        """The row and the sidebar's list now, and whether the list says what it should. No state: it is not in the list."""
        row, side = self.row(), self.probe.listed(self.key)
        self.say(f"  {clock(time.time())} {what:9} row     {self.probe.shown(row)}\n  {clock(time.time())} {what:9} sidebar {self.probe.told_side(side)}")
        self.table.append((what, f"{row[0]}: {short(row[1], 60)}", self.probe.told_side(side)))
        if state is None:
            return self.said(side is None, f"{what}: the sidebar's list has the terminal no more")
        right = side and (side["state"], side["failed"], side["live"]) == (state, failed, live) and detail in side["detail"] and row[0] == state
        self.said(right, f"{what}: the row and the list say {state}{f' with “{detail}”' if detail else ''}, {'failed' if failed else 'not failed'}, "
                         f"{'live' if live else 'not live'}")

    def until(self, state, detail="", seconds=60):
        return wait(lambda: self.row()[0] == state and detail in (self.row()[1] or ""), seconds)

    def on_screen(self, pattern, seconds=30, since=0):
        return wait(lambda: re.search(pattern, self.terminal.text(since), re.S | re.I), seconds)

    def attach(self):
        if self.terminal:
            self.terminal.close()
        self.terminal = Terminal([self.probe.python, str(self.probe.bridge_file), "attach", self.key], self.probe.session)

    def follow(self, key):
        self.key = key
        self.keys.append(key)
        self.probe.agents_of[key] = self

    def run(self):
        try:
            self.steps()
        except Exception as error:
            self.good, self.error = False, error
            self.say(f"FAIL {error if isinstance(error, RuntimeError) else repr(error)}")
        finally:
            self.probe.working.discard(self)
            self.probe.met.set()

    def trust(self):
        """What the program asks before its first prompt in a new folder."""
        if self.provider == "agy" and self.on_screen(r"trust[^.]{0,60}(folder|workspace|project)|" + NEVER, 25):
            self.safe()
            wait(lambda: False, 1.5)
            self.at("trust?", "Needs you", "Antigravity asks whether to trust this folder")
            self.say(f"  {clock(time.time())} key       Enter (Yes, trust this folder)")
            self.terminal.key("enter")

    def safe(self):
        """Nothing is typed on a page that asks for a login or a consent."""
        found = re.search(NEVER, self.terminal.text(), re.I)
        if found:
            raise RuntimeError(f"stopped before any key: the program shows a page of its own (“{found.group()}”)")

    def opened(self, ready):
        self.attach()
        self.trust()
        self.need(self.until("Ready", ready, 60), f"{NAMES[self.provider]} is ready in the terminal")
        if self.provider == "opencode":
            self.need(self.on_screen("Ask anything", 30), "its screen takes a prompt")
        wait(lambda: False, 3)  # Its screen is there a little later than its first event.
        self.safe()
        self.at("opened", "Ready", ready)

    def turn(self, prompt, answer, what):
        self.say(f"\n{what}: {short(prompt, 130)}")
        self.terminal.ask(prompt)
        self.need(self.until("Review", answer, 90), f"the turn ends with “{answer}”")
        self.at("answered", "Review", answer)

    def steps(self):
        ready = dict(codex="Codex is ready", agy="Antigravity is ready", opencode="Opening OpenCode", shell="Shell is ready")[self.provider]
        self.say(f"\nOPENED: bridge create … {self.provider}, bridge open" if self.provider != "shell" else
                 "\nOPENED: bridge create … codex, whose terminal stays closed, and bridge add-terminal … shell")
        with self.probe.making:  # Beads has one writer.
            began = time.time()
            self.follow(self.probe.bridge("create", f"Probe {self.provider}", str(self.work), "", self.provider if self.provider != "shell" else "codex"))
            self.say(f"  {clock(time.time())} made      in {time.time() - began:.1f} s")
        stream = self.key
        if self.provider == "shell":  # A workstream has an agent first, which is not opened here. The shell is its second terminal.
            self.keys.clear()
            self.follow(self.probe.bridge("add-terminal", stream, "shell"))
        else:
            self.probe.bridge("open", self.key)
        self.opened(ready)
        if self.provider == "shell":
            return self.shell(stream)
        self.turn(FIRST, "First done", "ASKED")
        self.permission()
        self.killed()
        self.quit()
        self.say(f"\nOPENED AGAIN: bridge add-terminal … {self.provider}")
        self.follow(self.probe.bridge("add-terminal", stream, self.provider))
        self.opened(ready)
        self.turn(AGAIN, "Fourth done", "ASKED")
        self.failing()

    def shell(self, stream):
        for number in ("first", "second"):
            self.terminal.ask(f"echo {number} > {number}.txt; echo {number}-$((40 + 2))")
            self.need(self.on_screen(f"{number}-42"), f"the shell runs a command, and {number}.txt is {'there' if (self.work / f'{number}.txt').exists() else 'not there'}")
            self.at("used", "Ready", "Shell is ready")
            if number == "first":
                self.need(self.probe.meet(self), "the core is killed")
                self.at("no core", "Ready", "Shell is ready")
                self.need(self.probe.back(), "the app has started the core again")
                self.at("new core", "Ready", "Shell is ready")
                self.leave("exit")
                self.say("\nOPENED AGAIN: bridge add-terminal … shell")
                self.follow(self.probe.bridge("add-terminal", stream, "shell"))
                self.opened("Shell is ready")
        self.leave("exit")

    def permission(self):
        self.question(ASK, "asked.txt", "Second done")
        if self.provider == "agy":  # Its own prompt has no hook. This command is one that Meridian's hook makes it ask about.
            self.question(HELD, "held.txt", "Third done")

    def question(self, prompt, file, answer):
        self.say(f"\nA QUESTION: {prompt}")
        mark = len(self.terminal.data)
        self.terminal.ask(prompt)
        asked = self.on_screen(dict(codex=r"Would you like to run", agy=r"Do you want to proceed|Allow|Yes, ", opencode=r"Permission required")[self.provider], 60, mark)
        wait(lambda: self.row()[0] == "Needs you", 5)
        wait(lambda: False, 1.5)
        self.safe()
        self.need(asked and not (self.work / file).exists(), f"the program asks in its terminal, and {file} is not there")
        lines = [short(line, 110) for line in self.terminal.text(mark).splitlines() if re.search(r"\ballow|\byes\b|\bno\b|reject|proceed|like to run", line, re.I)]
        for line in list(dict.fromkeys(lines))[-8:]:
            self.say("    | " + line)
        silent = self.provider == "agy" and file == "asked.txt"  # Antigravity has no hook for its own prompt.
        self.at("asks", "Working" if silent else "Needs you", {"asked.txt": "waiting for approval", "held.txt": "uses Meridian's Linear key"}[file] if not silent else "")
        key = dict(codex="y", agy="enter", opencode="enter")[self.provider]
        self.say(f"  {clock(time.time())} key       {key}")
        self.terminal.key(key)
        self.need(self.until("Review", answer, 60), f"the turn ends with “{answer}”")
        self.at("answered", "Review", answer)
        self.said((self.work / file).exists(), f"{file} is there: the command ran")
        if silent:
            self.say("note Antigravity has no hook for its own prompt, so nothing says “Needs you” while it asks (docs/workstreams.md)")

    def done(self):
        path = self.work / "steps.txt"
        return path.read_text().split() if path.exists() else []

    def killed(self):
        steps = STEPS[self.provider]
        work = WORK.replace("STEPS", str(steps))
        self.say(f"\nTHE CORE IS KILLED WHILE IT WORKS: {short(work, 130)}")
        self.terminal.ask(work)
        self.need(wait(lambda: len(self.done()) >= 2, 90), f"it works: {len(self.done())} steps are done")
        self.at("working", "Working")
        self.need(self.probe.meet(self), "the core is killed")
        self.at("no core", "Working")
        back = self.probe.back()
        self.need(back, f"the app has started the core again after {self.probe.gap:.1f} s, at step {len(self.done())}")
        self.said(len(self.done()) < steps, "it was still at work then")
        self.at("new core", "Working")
        self.need(self.until("Review", "All steps done", 150), "the turn goes on and ends with “All steps done”")
        self.at("answered", "Review", "All steps done")
        self.said(self.done() == [str(n) for n in range(1, steps + 1)], f"the steps that ran: {' '.join(self.done())}")

    def leave(self, command):
        self.say(f"  {clock(time.time())} types     {command}")
        self.terminal.ask(command)
        wait(lambda: self.probe.listed(self.key) is None, 20)
        self.at("ended")

    def quit(self):
        command = dict(codex="/quit", agy="/exit", opencode="/exit")[self.provider]
        self.say(f"\nQUIT: {command}")
        self.terminal.ask(command)
        if not self.until("Ready", "Shell is ready", 8):
            self.terminal.key("enter")  # The first one chose the command from a list.
        self.need(self.until("Ready", "Shell is ready", 20), "the program has ended and left a shell")
        self.at("quit", "Ready", "Shell is ready")
        self.leave("exit")

    def failing(self):
        self.say("\nSTARTED AGAIN: the terminal's host is stopped, as when the Mac restarts, and then bridge open")
        self.probe.stop_host(self.key)
        self.need(wait(lambda: not (self.probe.listed(self.key) or {}).get("live"), 20), "the terminal does not run any more")
        self.at("stopped", "Review", "Fourth done", live=False)
        way = f"http://127.0.0.1:{self.probe.network.server_address[1]}"
        self.probe.bridge("open", self.key, **(dict(HTTPS_PROXY=way, https_proxy=way, NO_PROXY="localhost,127.0.0.1") if self.provider == "agy" else {}))
        self.attach()
        self.need(self.on_screen("Fourth done", 60), "it shows its conversation again")
        wait(lambda: False, 4)
        self.at("resumed", *dict(codex=("Review", "Fourth done"), agy=("Ready", "Antigravity is ready"), opencode=("Ready", "Opening OpenCode"))[self.provider])
        self.safe()
        if self.provider == "codex":
            self.turn(LOST, "Fifth done", "ASKED")
            self.say("\nOPENED AGAIN, with a model that does not exist: bridge add-terminal … codex")
            config = self.probe.user / ".codex/config.toml"
            config.write_text('model = "probe-no-such-model"\n' + config.read_text())
            self.follow(self.probe.bridge("add-terminal", self.keys[0], "codex"))
            self.opened("Codex is ready")
        if self.provider == "agy":
            self.say(f"  {clock(time.time())} its network is cut, after {len(self.probe.network.open) // 2} connections")
            self.probe.network.stop()
        self.say(f"\nAN ERROR: {LOST}")
        mark = len(self.terminal.data)
        self.terminal.ask(LOST)
        self.need(self.until("Needs you", ERROR[self.provider], 180), f"the turn ends with an error that says “{ERROR[self.provider]}”")
        self.at("error", "Needs you", ERROR[self.provider], failed=True)
        self.say("    | " + short(" ".join(self.terminal.text(mark).split())[-160:], 160))


class Probe:
    def __init__(self, build, chosen):
        self.temp = Path(tempfile.mkdtemp(prefix="mal.", dir="/tmp")).resolve()
        self.build, self.copy, self.user, self.home = Path(build).resolve(), self.temp / "Meridian.app", self.temp / "user", self.temp / "home"
        self.sockets, self.bundle, self.python = sockets(self.home), f"local.meridian.agents-live-{os.getpid()}", "/usr/bin/python3"
        self.bridge_file, self.app, self.db, self.good, self.ended = self.copy / "Contents/Resources/streams_real.py", None, None, True, False
        self.rows, self.agents_of, self.lock, self.met, self.again, self.gap = {}, {}, threading.Lock(), threading.Event(), threading.Event(), 0
        self.chosen, self.waiting, self.working, self.sent = chosen, set(), set(), self.temp / "sent"
        self.making, self.killed, self.at, self.until = threading.Lock(), threading.Event(), None, None
        self.agents, self.untested, self.owned, self.printed, self.network, self.model = [], {}, False, set(), None, None
        self.logins = {provider: LOGINS[provider] for provider in chosen if provider in LOGINS}
        self.before = {provider: self.token(Path.home() / name) for provider, name in self.logins.items()}

    def said(self, done, text):
        self.good = self.good and bool(done)
        print(f"{'ok  ' if done else 'FAIL'} {text}", flush=True)
        return done

    # MARK: The copy

    def make(self):
        real = {REAL.resolve(), sockets(REAL), sockets(REAL.resolve())}
        used = dict(data=self.home, database=self.home / "activity.sqlite", core=self.home / "core.sock", spool=self.home / "spool",
                    events=self.home / "events", sockets=self.sockets)
        clear = not any(path == other or other in path.parents or path in other.parents for path in used.values() for other in real)
        self.said(clear, "no path of this run is the installed app's: " + ", ".join(f"{name} {path}" for name, path in used.items()))
        if not clear or self.sockets.exists():
            sys.exit("REFUSED: a path of this run is in use.")
        self.owned = True  # From here on the sockets' folder is this run's.
        subprocess.run(["cp", "-cR", self.build, self.copy], check=True)
        for folder in (self.home, self.sent, self.temp / "bin", self.temp / "agents", self.user / "Library", self.user / ".codex/rules",
                       self.user / ".gemini/antigravity-cli", self.user / ".gemini/config", self.user / ".config/opencode",
                       self.temp / "recorder", *(self.temp / "work" / provider for provider in NAMES)):
            folder.mkdir(parents=True, mode=0o700)
        for provider in NAMES:
            step = self.temp / "work" / provider / "step.sh"
            step.write_text("#!/bin/sh\necho \"$1\" >> steps.txt\nsleep 1\necho \"step $1 is done\"\n")
            step.chmod(0o755)
        self.programs()
        resources = self.copy / "Contents/Resources"
        (resources / "streams.py").rename(self.bridge_file)
        (resources / "streams.py").write_text(WRAPPER)
        subprocess.run(["/usr/libexec/PlistBuddy", "-c", f"Set CFBundleIdentifier {self.bundle}", self.copy / "Contents/Info.plist"], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", self.copy], check=True, capture_output=True)
        subprocess.run(["clang", "-fobjc-arc", "-dynamiclib", "-framework", "Cocoa", "-framework", "UserNotifications",
                        HERE / "WatchAppProbe.m", "-o", self.temp / "probe.dylib"], check=True)
        self.said(compared(self.build, self.copy, self.temp), f"the copy is the build, and the build is this commit; its bundle ID is {self.bundle}")

    def programs(self):
        """The settings of the agents in the probe's HOME, and the links to their logins."""
        self.network = Network(("127.0.0.1", 0), Network.RequestHandlerClass)
        threading.Thread(target=self.network.serve_forever, daemon=True).start()
        self.model = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=self.model.serve_forever, daemon=True).start()
        for name in self.logins.values():
            if (Path.home() / name).is_file():
                (self.user / name).symlink_to(Path.home() / name)
        (self.user / ".codex/config.toml").write_text(
            'approval_policy = "on-request"\nsandbox_mode = "workspace-write"\nmodel_reasoning_effort = "low"\ncheck_for_update_on_startup = false\n'
            f'[projects."{self.temp}/work/codex"]\ntrust_level = "trusted"\n')
        (self.user / ".codex/rules/default.rules").write_text('prefix_rule(pattern=["./step.sh"], decision="allow")\nprefix_rule(pattern=["touch"], decision="prompt")\n')
        (self.user / ".gemini/antigravity-unified-session").touch(0o600)  # Antigravity then reads its login from the file.
        known = Path.home() / ".gemini/antigravity-cli/cache/onboarding.json"
        if "agy" in self.chosen and known.is_file():  # Whether the user has been through its first pages. Without it they come, and the probe stops there.
            (self.user / ".gemini/antigravity-cli/cache").mkdir()
            (self.user / ".gemini/antigravity-cli/cache/onboarding.json").write_text(known.read_text())
        (self.user / ".gemini/antigravity-cli/settings.json").write_text(json.dumps(dict(
            model="Gemini Neon (Low)", permissions=dict(allow=["command(./step.sh)"], ask=["command(touch)", "command(echo)"]))))
        keep = f"f=$(mktemp {self.sent}/agy.$MERIDIAN_TERMINAL.XXXXXXXX) && cat > \"$f\"; echo '{{}}'"
        (self.user / ".gemini/config/hooks.json").write_text(json.dumps(dict(probe={
            name: [dict(matcher="*", hooks=[dict(type="command", command=keep, timeout=30)])] if name.endswith("ToolUse")
            else [dict(type="command", command=keep, timeout=30)]
            for name in ("SessionStart", "PreInvocation", "PreToolUse", "PostToolUse", "Stop")})))
        (self.temp / "recorder/index.js").write_text(RECORDER)
        (self.user / ".config/opencode/opencode.json").write_text(json.dumps(dict(
            autoupdate=False, model="probe/stand-in", small_model="probe/stand-in", provider=dict(probe=dict(
                npm="@ai-sdk/openai-compatible", name="Probe", options=dict(baseURL=f"http://127.0.0.1:{self.model.server_port}/v1", apiKey="none"),
                models={"stand-in": dict(name="Stand-in", tool_call=True, limit=dict(context=100000, output=4000))})), permission=dict(bash={"*": "ask", "./step.sh *": "allow"}), plugins=[(self.temp / "recorder").as_uri()])))
        claude = self.temp / "bin/claude"  # The app's setup check asks it.
        claude.write_text("#!/bin/sh\n[ \"$*\" = 'auth status' ] && echo '{\"loggedIn\": true}' && exit\nexit 1\n")
        browser = self.temp / "agents/open"
        browser.write_text(f"#!/bin/sh\necho asked >> {self.temp}/browser\nexit 1\n")
        for path in (claude, browser):
            path.chmod(0o755)
        base = dict(HOME=str(self.user), MERIDIAN_HOME=str(self.home), SHELL="/bin/sh", TMPDIR=os.environ.get("TMPDIR", "/tmp"),
                    USER=os.environ["USER"], LANG="en_US.UTF-8", TERM="xterm-256color", PYTHONDONTWRITEBYTECODE="1")
        self.env = dict(base, PATH=f"{self.temp}/bin:/usr/bin:/bin:/usr/sbin")
        where = {str(Path(found).parent): None for name in ("codex", "agy", "opencode") if (found := shutil.which(name))}
        self.session = dict(base, PATH=":".join([f"{self.temp}/agents", "/usr/bin", "/bin", "/usr/sbin", *where]), BROWSER="/usr/bin/true",
                            OPENCODE_DISABLE_AUTOUPDATE="1", AGY_CLI_DISABLE_AUTO_UPDATE="1", PROBE_SENT=str(self.sent / "opencode"))

    @staticmethod
    def token(path):
        """A login file's refresh token, as a hash. Only this one keeps the user logged in."""
        try:
            told = json.loads(path.read_text())
            return hashlib.sha256((told.get("tokens") or told.get("token"))["refresh_token"].encode()).hexdigest()
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def missing(self, provider):
        """Why a program cannot be tested, or None."""
        if provider == "shell":
            return None
        if not shutil.which(provider):
            return "it is not installed"
        asked = dict(codex=["codex", "login", "status"], agy=["agy", "models"], opencode=["opencode", "--version"])[provider]
        done = subprocess.run(asked, env=self.session, cwd=self.temp / "work" / provider, capture_output=True, text=True, timeout=60)
        text = done.stdout + done.stderr
        if re.search(r"not logged in|sign in", text, re.I):
            return "it is not logged in"
        return f"it does not start: {short(text, 200)}" if done.returncode else None

    # MARK: What the agents' steps use

    def bridge(self, *args, **more):
        done = subprocess.run([self.python, self.bridge_file, *args], env=dict(self.session, **more), cwd=self.temp / "work", capture_output=True,
                              text=True, timeout=120)
        if done.returncode:
            raise RuntimeError(f"bridge {args[0]}: {done.stderr[-600:]}")
        return done.stdout.strip()

    def listed(self, key):
        """The terminal as the bridge gives it to the app's sidebar, or None."""
        return next((item for row in json.loads(self.bridge("list")) for item in row["terminals"] if item["id"] == key), None)

    @staticmethod
    def told_side(found):
        return "not in the list" if not found else (f"{found['state']}: {short(found['detail'])} | failed: {'yes' if found['failed'] else 'no'} | "
                                                    f"live: {'yes' if found['live'] else 'no'} | now: {short(found['nowText'], 40) or '-'}")

    @staticmethod
    def shown(row):
        state, detail, reason, tool = row
        return f"{state}: {short(detail)} | reason: {reason or '-'} | tool: {short(tool, 40) or '-'}"

    def look(self):
        """Tells each agent every change of its rows, looked at 40 times a second."""
        db = sqlite3.connect((self.home / "activity.sqlite").as_uri() + "?mode=ro", uri=True, timeout=10)
        while not self.ended:
            with contextlib.suppress(sqlite3.OperationalError):
                db.execute("BEGIN")
                found = {key: (state, detail, reason if said == detail else None, tool) for key, state, detail, said, reason, tool in db.execute(
                    "SELECT a.id,a.state,a.detail,r.detail,r.reason,m.phrase FROM activity a LEFT JOIN activity_reasons r ON r.id=a.id "
                    "LEFT JOIN manager_tools m ON m.terminal=a.id")}
                db.execute("COMMIT")
                for key, row in found.items():
                    if self.rows.get(key) != row and key in self.agents_of:
                        self.agents_of[key].say(f"  {clock(time.time())} changed   row     {self.shown(row)}")
                        self.rows[key] = row
            time.sleep(0.025)

    def core(self):
        return next(iter(subprocess.run(["pgrep", "-P", str(self.app.pid), "-f", "meridian serve"], capture_output=True, text=True).stdout.split()), None)

    def owner(self):
        with contextlib.suppress(sqlite3.OperationalError):
            return self.db.execute("SELECT owner FROM activity_owner").fetchone()[0]

    def meet(self, agent):
        """Wait until every agent works, and then for the core's end."""
        with self.lock:
            self.waiting.add(agent)
        self.met.set()
        return self.killed.wait(300)

    def back(self):
        return self.again.wait(120)

    def end_core(self):
        """Kill the core once all agents that still run are at work, and wait for the app to start the next."""
        while self.working - self.waiting:
            self.met.wait(1)
            self.met.clear()
        if not self.waiting:
            return self.said(False, "the core was not killed: no program came so far")
        old, self.at = self.core(), time.time()
        os.kill(int(old), signal.SIGKILL)
        print(f"  {clock(self.at)} the core {old} is killed, while {', '.join(NAMES[agent.provider] for agent in self.waiting)} are at work", flush=True)
        os.kill(self.app.pid, signal.SIGSTOP)
        time.sleep(HELD_FOR - 2)
        left = subprocess.run(["ps", "-o", "stat=", "-p", old], capture_output=True, text=True).stdout.strip()
        self.said(not left or left.startswith("Z"), f"{clock(time.time())} no core runs")
        self.killed.set()
        time.sleep(2)
        os.kill(self.app.pid, signal.SIGCONT)
        came = wait(lambda: (now := self.core()) and now != old and str(self.home / "core.sock").replace("/private/tmp", "/tmp") in self.files_of(now), 90)
        self.gap = time.time() - self.at
        self.said(came, f"{clock(time.time())} the app, held for {HELD_FOR} s, has started the core again, as process {self.core()}, after {self.gap:.1f} s, and it has its socket")
        self.until = time.time()
        self.said(self.owner() == "core", f"activity_owner says {self.owner()}")
        self.again.set()
        if came:
            self.checked()

    def hosts(self, key):
        return subprocess.run(["/usr/sbin/lsof", "-t", "-U", "-a", "-c", "meridian-host", str(self.sockets / key)], capture_output=True, text=True).stdout.split()

    def stop_host(self, key):
        """End everything in the terminal at once, as a restart of the Mac does: nobody can say that it was closed."""
        table = [line.split() for line in subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout.splitlines()]
        found = self.hosts(key)
        for pid in found:
            found.extend(child for child, parent in table if parent == pid and child not in found)
        for pid in found:
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pid), signal.SIGKILL)

    def files_of(self, pid):
        names = subprocess.run(["/usr/sbin/lsof", "-n", "-P", "-w", "-Fn", "-p", str(pid)], capture_output=True, text=True).stdout.splitlines()
        return sorted({name[1:].replace("/private/tmp", "/tmp") for name in names
                       if re.search(r"activity\.sqlite$|\.sock\b|/meridian-[0-9a-f]{12}|Application Support/Meridian", name)})

    def checked(self):
        """Where the app, its core and the hosts are, and which of Meridian's files they have open."""
        ours = (str(self.temp).replace("/private/tmp", "/tmp"), str(self.sockets))
        for name, pid in [("app", str(self.app.pid)), ("core", self.core()), *((f"host of {agent.provider}", pid) for agent in self.agents if agent.key for pid in self.hosts(agent.key))]:
            names = subprocess.run(["/usr/sbin/lsof", "-w", "-a", "-d", "txt", "-Fn", "-p", pid], capture_output=True, text=True).stdout
            runs, files = next((line[1:] for line in names.splitlines() if line.startswith("n")), "nothing"), self.files_of(pid)
            self.said(runs.startswith(str(self.copy)) and all(file.startswith(ours) for file in files),
                      f"{name} {pid} runs {runs}; open: {', '.join(files) or 'no database or socket of Meridian'}")

    # MARK: The event log

    def lines(self):
        """Each line of the files with its text."""
        return [(text, json.loads(text)) for path in sorted((self.home / "events").glob("*.jsonl")) for text in path.read_text().splitlines()]

    def told(self, agent, key):
        """What the agent sent in a terminal, with the time, by the probe's own witness: for Antigravity its hooks, for
        OpenCode what Meridian's plugin makes of the program's events."""
        if agent.provider == "agy":
            return sorted((path.stat().st_mtime, self.sign("agy", json.loads(path.read_text()))) for path in self.sent.glob(f"agy.{key}.*"))
        found, pending, reply = [], set(), []
        for event in map(json.loads, (self.sent / "opencode").read_text().splitlines()):
            kind, data, failed = event["type"], event["data"], False
            if not event["mine"] or event["terminal"] != key:
                continue
            one, said = data.get("id") or (data.get("form") or {}).get("id"), None
            if kind == "session.inbox.enqueued" and data["item"]["type"] == "user" and not pending:
                said = "Working", "OpenCode received a prompt."
            elif kind == "session.execution.started":
                pending, reply, said = set(), [], ("Working", "OpenCode is working.")
            elif kind == "session.step.started":
                reply = []
            elif kind == "session.text.ended":
                reply.append(data["text"])
            elif kind in ("permission.asked", "form.created"):
                pending.add(one)
                said = "Needs you", data.get("message") or (data.get("form") or {}).get("title") or "OpenCode is waiting for approval."
            elif kind in ("permission.replied", "form.replied", "form.cancelled"):
                pending.discard(data.get("requestID") or one)
                said = None if pending else ("Working", "OpenCode is working.")
            elif kind == "session.execution.succeeded":
                said = "Review", "\n\n".join(reply) or "OpenCode finished its turn."
            elif kind == "session.execution.failed":
                said, failed = ("Needs you", data["error"].get("message") or "OpenCode could not complete its turn."), True
            elif kind == "session.execution.interrupted":
                said = "Ready", "Turn interrupted."
            if said:
                found.append((event["at"], (*said, failed)))
        return found

    @staticmethod
    def sign(provider, event):
        """All of an event that the log keeps, but for the path of the transcript."""
        if provider == "agy":
            tool = event.get("toolCall") or {}
            return tuple(str(part) for part in (event.get("hookEventName"), event.get("invocationNum"), tool.get("name"), (tool.get("args") or {}).get("toolSummary"),
                                                event.get("terminationReason"), event.get("error"), event.get("fullyIdle"), event.get("conversationId")))
        return event.get("state"), event.get("detail"), bool(event.get("failed"))

    @staticmethod
    def named(provider, event):
        """An event in few words."""
        tool = event.get("toolCall") or {}
        return " ".join(str(part) for part in ((event.get("hookEventName"), event.get("invocationNum"), (tool.get("args") or {}).get("toolSummary"), event.get("terminationReason"))
                                               if provider == "agy" else (event.get("state"), event.get("detail"))) if part is not None)

    def tampered(self, agent):
        """Whether `judge` notices a log that is not right: changed copies of this run's."""
        whole = self.lines()
        events = [number for number, (_, line) in enumerate(whole) if line["terminal"] == agent.keys[0] and line["provider"] != "meridian"]
        if len(events) < 5:
            return
        one, other = events[len(events) // 2], events[len(events) // 2 + 2]
        swapped = list(whole)
        for here, there in ((one, other), (other, one)):
            line = dict(whole[there][1], time=whole[here][1]["time"])
            swapped[here] = json.dumps(line), line
        for what, lines in (("a line lost", whole[:one] + whole[one + 1:]), ("a line twice", whole[:one] + [whole[one]] + whole[one:]),
                            ("a line lost and another twice", whole[:one] + [whole[other]] + whole[one + 1:]), ("two events in each other's place", swapped)):
            copy = Agent(self, agent.provider)
            copy.keys = agent.keys
            self.judge(copy, lines)
            agent.said(not copy.good, f"a copy of this log with {what} does not pass")

    def judge(self, agent, whole=None):
        """Each event is one line, one id of core_applied and one of core_log, and each change of the row is a line's."""
        self.db.commit()
        lines = sorted(((text, line) for text, line in whole or self.lines() if line["terminal"] in agent.keys), key=lambda pair: pair[1]["time"])
        events, changes = [pair for pair in lines if pair[1]["provider"] != "meridian"], [pair for pair in lines if pair[1]["provider"] == "meridian"]
        applied = {name for name, in self.db.execute("SELECT id FROM applied")}
        kept = [(name, text) for name, text in self.db.execute("SELECT id,line FROM logged ORDER BY n") if json.loads(text)["terminal"] in agent.keys]
        ids = {text: name for name, text in kept if name}
        agent.say(f"\n{NAMES[agent.provider]} in the event log")
        for text, line in lines:
            sides = [(line.get(side, {}).get("activity") or [None] * 3)[1:3] for side in ("before", "after")]
            what = f"recorded: {line.get('source')}" if line["provider"] == "meridian" else self.named(line["provider"], line["event"])
            agent.say(f"  {clock(line['time'])} line {short(what, 46):46} " + " -> ".join(f"{state}: {short(detail, 40)}" for state, detail in (sides if sides[0] != sides[1] else sides[:1]))
                      + ("" if line["provider"] == "meridian" else f"; id {ids.get(text, 'NOT in core_log')}{'' if ids.get(text) in applied else ' NOT in core_applied'}")
                      + (f"; FAILED {line['failed']}" if "failed" in line else "") + (f"; skipped {line['skipped']}" if "skipped" in line else ""))
        if agent.provider in ("agy", "opencode"):
            for key in agent.keys:
                sent, logged = self.told(agent, key), [(line["time"], self.sign(line["provider"], line["event"])) for _, line in events if line["terminal"] == key]
                same = bool(sent) and [event for _, event in sent] == [event for _, event in logged]
                apart = max((abs(one - other) for (one, _), (other, _) in zip(sent, logged)), default=0)
                agent.said(same and apart < SKEW, f"terminal {key}: {len(sent)} events sent, by the witness, and {len(logged)} lines, "
                           + (f"the same in the same order, at most {apart:.1f} s apart" if same else "NOT the same"))
                for number, (one, other) in enumerate(zip(sent, logged) if not same else ()):
                    if one[1] != other[1]:
                        agent.say(f"    the first that differs is number {number + 1}: {short(one[1], 120)} and {short(other[1], 120)}")
                        break
                twins = sum(1 for (_, one), (_, other) in zip(sent, sent[1:]) if one == other)
                agent.said(not twins, f"terminal {key}: {twins} events are like the one before them, which this could not tell apart")
        else:
            agent.say(f"  {NAMES[agent.provider]} has no hooks" + (": Meridian asks it every second, and each change of the row has a line." if agent.provider == "codex" else "."))
            agent.said(not events, "no line of an event")
        texts = lambda pairs: collections.Counter(text for text, _ in pairs)
        by_id, without = [(text, name) for name, text in kept if name], [(text, name) for name, text in kept if not name]
        agent.said(texts(events) == texts(by_id) and len(set(ids)) == len(events), f"the texts of the {len(events)} lines of events are those of the {len(by_id)} ids of core_log, each once")
        agent.said({name for _, name in by_id} <= applied, f"{len({name for _, name in by_id} & applied)} of these {len(by_id)} ids are in core_applied")
        agent.said(texts(changes) == texts(without), f"the texts of the {len(changes)} lines of recorded changes are those of the {len(without)} in core_log without an id")
        gap = [line for _, line in lines if self.at and self.until and self.at <= line["time"] < self.until]
        agent.say(f"note {len(gap)} of these lines are of the {(self.until or 0) - (self.at or 0):.1f} s without a core: " + (", ".join(
            clock(line["time"]) + " " + (line["source"] if line["provider"] == "meridian" else self.named(line["provider"], line["event"])) for line in gap) or "-"))
        failed = [line for _, line in lines if "failed" in line or "skipped" in line]
        agent.said(not failed, f"{len(failed)} lines say that a hook failed or that its event was left out")
        for key in agent.keys:
            steps = lambda rows: [row for number, row in enumerate(rows) if not number or rows[number - 1] != row]
            wrote = steps([tuple(row) for row in self.db.execute("SELECT state,substr(detail,1,4000) FROM seen WHERE terminal=? ORDER BY n", (key,))])
            said = steps([tuple(line["after"]["activity"][1:3]) for _, line in lines if line["terminal"] == key and line.get("after", {}).get("activity")])
            agent.said(wrote == said, f"terminal {key}: its row had {len(wrote)} states one after the other, and the lines tell {len(said)}, " + ("the same" if wrote == said else "OTHERS"))
            if wrote != said:
                for name, rows in (("row", wrote), ("log", said)):
                    agent.say(f"    {name}: " + " > ".join(f"{state}: {short(detail, 30)}" for state, detail in rows))
        if agent.provider == "codex":
            records = sorted((record for path in (self.user / ".codex/sessions").rglob("*.jsonl") for record in map(json.loads, path.open())
                              if record.get("type") == "event_msg"), key=lambda record: record["timestamp"])
            begun = sum(1 for record in records if record["payload"].get("type") == "task_started")
            replies = [record["payload"]["last_agent_message"] for record in records if record["payload"].get("type") == "task_complete" and record["payload"].get("last_agent_message")]
            told = [line["after"]["activity"][1:3] for _, line in changes if line["source"] == "codex"]
            ends = [detail for state, detail in told if state == "Review" and detail != "Codex finished its turn."]
            early = sum(1 for state, detail in told if state == "Review") - len(ends)
            agent.say(f"note {early} lines say Review without a reply. codex_session.status says so of a turn in progress whose thread is read as idle")
            agent.said(replies and replies == ends, f"its own files have {len(replies)} replies, and the lines tell {len(ends)}, " + ("the same in the same order" if replies == ends else "OTHERS"))
            errors = sum(1 for state, detail in told if state == "Needs you" and ERROR["codex"] in detail)
            agent.said(begun == len(ends) + errors, f"its own files have {begun} turns begun, and the lines tell {len(ends)} replies and {errors} errors")

    # MARK: The run

    @staticmethod
    def installed():
        """The processes of the installed app and of its core."""
        return subprocess.run(["pgrep", "-f", "^/Applications/Meridian.app/Contents/(MacOS/Meridian|Helpers/meridian serve)"], capture_output=True, text=True).stdout.split()

    def run(self):
        print(f"times are UTC; it is {time.strftime('%Y-%m-%d %H:%M:%S %z')} here")
        installed = self.installed()
        self.make()
        self.untested = {provider: why for provider in self.chosen if (why := self.missing(provider))}
        for provider, why in self.untested.items():
            print(f"NOT TESTED: {NAMES[provider]}, because {why}")
        versions = {name: subprocess.run([name, "--version"], env=self.session, cwd=self.temp, capture_output=True, text=True).stdout.strip()
                    for name in self.chosen if name != "shell" and name not in self.untested}
        print("programs: " + ", ".join(f"{NAMES[name]} {version}" for name, version in versions.items()))
        self.bridge("list")  # Makes the database, which the user's folder has. Without one the app's core tries again after a minute.
        self.app = subprocess.Popen([self.copy / "Contents/MacOS/Meridian", "-didMigrateBrandPreferences", "YES"], cwd=self.temp / "work", stdout=subprocess.DEVNULL,
                                    env=dict(self.env, DYLD_INSERT_LIBRARIES=str(self.temp / "probe.dylib"), PROBE_PRESS="-"), stderr=subprocess.DEVNULL)
        self.db = sqlite3.connect(self.home / "activity.sqlite", timeout=20, check_same_thread=False)
        if not self.said(wait(lambda: self.owner() == "core" and self.core(), 40), "the app starts and its core takes the tables over"):
            return
        self.db.executescript(AUDIT)
        self.db.commit()
        self.agents = [Agent(self, provider) for provider in self.chosen if provider not in self.untested]
        self.working = set(self.agents)
        threading.Thread(target=self.look, daemon=True).start()
        for agent in self.agents:
            agent.start()
        wait(lambda: all(agent.error or agent.key and self.hosts(agent.key) for agent in self.agents), 90)
        self.checked()
        self.end_core()
        for agent in self.agents:
            agent.join()
        time.sleep(3)
        for agent in self.agents:
            try:
                self.judge(agent)
                self.tampered(agent)
            except Exception as error:
                agent.said(False, f"its events could not be judged: {error!r}")
            self.tell(agent, versions.get(agent.provider, ""))
        print(f"\n{'=' * 100}\nAll together")
        left = [path.name for path in (self.home / "spool").glob("*")] if (self.home / "spool").exists() else []
        self.said(not left, f"{len(left)} events left in the spool")
        waiting = self.db.execute("SELECT count(*) FROM core_log WHERE line IS NOT NULL").fetchone()[0]
        self.said(not waiting, f"{waiting} lines of core_log not in the file yet")
        self.said(self.owner() == "core", f"activity_owner says {self.owner()} at the end")
        # An event's id is <time>-<process>. A command that is no part of one has a number behind it.
        events = {name for name, in self.db.execute("SELECT id FROM applied") if name.count("-") == 1}
        logged = {name for name, in self.db.execute("SELECT id FROM logged WHERE id IS NOT NULL")}
        self.said(events == logged, f"{len(events)} ids of events in core_applied and {len(logged)} in core_log, {'the same' if events == logged else 'NOT the same'}")
        self.said(not (self.temp / "browser").exists(), "no program wanted to open a browser")
        now = self.installed()
        self.said(now == installed, f"the installed app and its core run as before, as processes {', '.join(installed) or 'none'}")
        there = [key for agent in self.agents for key in agent.keys if (sockets(REAL) / key).exists()]
        self.said(not there, f"{len(there)} terminals of this run in the installed app's folder of sockets")
        print("\nTable")
        for agent in self.agents:
            for what, row, side in agent.table:
                print(f"| {NAMES[agent.provider]} | {what} | {row} | {side.split(' | now')[0]} |".replace("| failed", "; failed").replace("| live", "; live"))

    def tell(self, agent, version=""):
        print(f"\n{'=' * 100}\n{NAMES[agent.provider]} {version}")
        print("\n".join(agent.out))
        self.printed.add(agent)
        self.good = self.good and agent.good

    def verdict(self):
        """The last line, and the exit code."""
        tested = ", ".join(NAMES[agent.provider] + (" with a stand-in model" if agent.provider == "opencode" else "") for agent in self.agents) or "nothing"
        rest = [NAMES[name] for name in NAMES if name not in {agent.provider for agent in self.agents}]
        print(f"{'FAIL' if not self.good else 'NOT ALL TESTED' if self.untested else 'PASS'}: {tested}" + (f"; not tested: {', '.join(rest)}" if rest else ""))
        return 1 if not self.good else 2 if self.untested else 0

    def ours(self):
        """The processes that run from the copy or were started with this run's HOME or data folder."""
        found, names = {}, {f"HOME={self.user}", f"MERIDIAN_HOME={self.home}"}
        for line in subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True).stdout.splitlines():
            pid, program = line.split(None, 1)
            if program.startswith(f"{self.copy}/"):
                found[int(pid)] = program
        for line in subprocess.run(["ps", "eww", "-axo", "pid=,command="], capture_output=True, text=True).stdout.splitlines():
            pid, command = line.split(None, 1)
            if names & set(command.split()):
                found[int(pid)] = command
        return found

    def logged_in(self):
        """The user's logins are as they were. A program that refreshes one may put a file in the place of the link."""
        for provider, name in self.logins.items():
            here, link = Path.home() / name, self.user / name
            if link.is_symlink():
                link.unlink()  # The link, not what it leads to.
            self.said(self.token(here) == self.before[provider], f"the user's refresh token in {name} is the one from before")
            if link.is_file() and not self.said(self.token(link) == self.token(here), f"{NAMES[provider]} wrote a file of its own in the place of the link, with the user's refresh token"):
                kept = Path(tempfile.mkdtemp(prefix="agents-live-login.")) / link.name
                shutil.copy2(link, kept)
                print(f"kept: {kept}")

    def clean(self):
        self.ended = True
        for agent in self.agents:
            for key in agent.keys:
                if self.hosts(key):
                    self.stop_host(key)
            if agent.terminal:
                agent.terminal.close()
        if self.app and self.app.poll() is None:
            os.kill(self.app.pid, signal.SIGCONT)
            self.app.send_signal(signal.SIGUSR1)  # It quits as from its menu, and its core with it.
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.app.wait(15)
            if self.app.poll() is None:
                self.app.kill()
                self.app.wait()
        for pid, command in self.ours().items():
            print(f"stopped what was left: {pid} {short(command.replace(str(self.temp), '…'), 60)}")
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGTERM)
        for server in filter(None, (self.network, self.model)):
            server.shutdown()
        for agent in self.agents:
            if agent not in self.printed:
                self.tell(agent)
        self.logged_in()
        if os.environ.get("PROBE_KEEP"):
            for agent in self.agents:
                (self.temp / f"screen.{agent.provider}").write_bytes(agent.terminal.data if agent.terminal else b"")
            print("kept", self.temp)
        else:
            shutil.rmtree(self.temp, ignore_errors=True)  # Made by mkdtemp, and its links to the logins are gone.
            if self.owned and self.sockets.is_dir() and not self.sockets.is_symlink():
                shutil.rmtree(self.sockets, ignore_errors=True)
        subprocess.run(["defaults", "delete", self.bundle], capture_output=True)


def main(build, *chosen):
    given = os.environ.get("MERIDIAN_HOME")
    if given and Path(given).expanduser().resolve() == REAL.resolve():
        sys.exit("REFUSED: MERIDIAN_HOME is the installed app's data folder. Run it with `env -u MERIDIAN_HOME`.")
    if set(chosen) - set(NAMES):
        sys.exit(__doc__)
    probe = Probe(build, chosen or tuple(NAMES))
    try:
        probe.run()
    except BaseException:
        probe.good = False
        raise
    finally:
        probe.clean()
        code = probe.verdict()
    return code


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
