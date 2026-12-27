"""The event log while the core owns the tables: every event has one line, the one that Python would have written.

What is expected is never typed here where it can be made: the same events go through `streams.py hook` in a home whose
tables are Python's, and its lines are compared with those of the core. The programs are those of test_core_hook.py.
"""
import concurrent.futures
import contextlib
import datetime
import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_core_hook as hook

streams, event_log = hook.streams, hook.streams.event_log
bash, call = hook.bash, hook.call
setUpModule = hook.setUpModule
LONG = "caf\u00e9 \U0001f600 " * 1000  # More characters than the log keeps, and more bytes than characters.


def named(name, **fields):
    return dict(dict(session_id="sid", hook_event_name=name), **fields)


# (terminal, event): every kind of event, in the order of a session. A refused call is t-q's, which is a question's.
SESSION = [
    ("t-1", named("SessionStart", source="startup", transcript_path="/t.jsonl", cwd="/private")),
    ("t-1", named("UserPromptSubmit", prompt="private")),
    ("t-1", bash("make private", description=5)),
    ("t-1", call("Bash", {"command": "private", "description": LONG})),
    ("t-1", call("Bash", {"command": "private", "description": LONG}, "PostToolUse", tool_response="private")),
    ("t-1", call("Read", {"file_path": "/private/a.md"}, "PostToolUseFailure", error="private")),
    ("t-1", call("Bash", {"command": "make"}, "PermissionRequest")),
    ("t-1", named("Notification", message=LONG, notification_type="permission_prompt")),
    ("t-1", call("Bash", {"command": "make"}, "PermissionDenied", reason="private")),
    ("t-1", named("SubagentStart", agent_id="a", agent_type="Explore")),
    ("t-1", call("Grep", {"path": "/private/x", "pattern": "private"}, agent_id="a")),
    ("t-1", call("Bash", {"command": "make"}, "PermissionRequest", agent_id="a", agent_type="Explore")),
    ("t-1", call("Bash", {"command": "make"}, "PostToolUse", agent_id="a")),
    ("t-1", named("SubagentStop", agent_id="a", agent_transcript_path="/a.jsonl", last_assistant_message=LONG)),
    ("t-1", call("AskUserQuestion", {"questions": []})),
    ("t-1", call("ExitPlanMode", {"plan": "private"})),
    ("t-1", bash(hook.KEY_COMMANDS[0])),
    ("t-q", bash("make private")),
    ("t-q", bash("make private", session_id="after-clear")),
    ("t-1", bash("ls", session_id="after-clear")),
    ("t-1", named("Stop", last_assistant_message=LONG)),
    ("t-1", named("StopFailure", error_details="Overloaded.")),
    ("t-1", named("UserPromptSubmit", prompt="private")),
    ("t-1", named("SessionStart", source="compact")),
    ("t-1", named("Interrupt", reason="stop")),
    ("t-1", named("UserPromptSubmit", prompt="private")),
    ("t-1", named("UserPromptSubmit", prompt="private", source="private")),  # Queued: Claude may go on after the next Interrupt.
    ("t-1", bash("make")),
    ("t-1", call("Bash", {"command": "make"}, "PermissionRequest")),
    ("t-1", named("Interrupt", reason="stop", source="user", via="terminal")),
    ("t-1", named("Interrupt", reason="permission_denied", source="user", via="terminal")),
    ("t-1", named("Stop", last_assistant_message="Done.")),
    ("t-1", named("Interrupt", reason="permission_denied", source="user", via="terminal")),  # Claude did not wait for its hook.
    ("t-1", named("SessionStart", source="private")),
    ("t-1", named("SessionStart", source={"compact": "private"})),
]
AGENTS = "SELECT role,state,path,result FROM agents"
LINES = len(SESSION) - 1  # An event of another conversation has none, unless a gate refused it.


class LogCase(hook.ProgramCase):
    maxDiff = 3000

    def world(self, name):
        """A second home beside the test's own, as a case of its own."""
        world = type(self)("setUp")
        world.setUp()
        self.addCleanup(world.doCleanups)
        return world

    def serve(self, **env):
        core = subprocess.Popen([str(self.program), "serve"], env=dict(self.env, **env), stdin=subprocess.PIPE)
        self.addCleanup(lambda: core.poll() is None and core.communicate(timeout=30))
        self.until(lambda: self.status() == "Running\n")
        return core

    def lines(self):
        """Every line of the log. A line that is no JSON fails the test."""
        return [json.loads(line) for path in sorted((self.home / "events").glob("*.jsonl"))
                for line in path.read_text().splitlines()]

    def logged(self, count):
        """The lines once there are so many, and a moment later, when one too many would be there as well."""
        self.until(lambda: len(self.lines()) >= count)
        time.sleep(1.5 if self.status() == "Running\n" else 0)
        return self.lines()

    def rows(self, query, *values):
        with contextlib.closing(sqlite3.connect(self.home / "activity.sqlite", timeout=10)) as db, db:
            return db.execute(query, values).fetchall()

    def waiting(self):
        return self.rows("SELECT count(*) FROM core_log WHERE line IS NOT NULL")[0][0]


def plain(line):
    """The line without what no two runs share: how long it took, and when."""
    line = dict(line, seconds="seconds" in line)
    assert abs(line.pop("time") - time.time()) < 600
    return line


class LogTests(LogCase):
    def expected(self):
        """The lines Python writes for the session while it owns the tables, and the subagents it then has."""
        world = self.world("python")
        for key, event in SESSION:
            world.run_python(event, key)
        return [plain(line) for line in world.lines()], world.rows(AGENTS)

    def test_every_event_has_the_line_that_python_writes(self):
        def with_core(world, run):
            core = world.serve()
            for key, event in SESSION:
                run(world)(event, key)
            found = world.logged(LINES)
            core.communicate(timeout=30)
            return found, world

        def alone(world, run):
            world.owned()
            for key, event in SESSION:
                run(world)(event, key)
            return world.logged(LINES), world

        def pythons(world, run):
            for key, event in SESSION:
                run(world)(event, key)
            world.until(lambda: len(world.lines()) >= LINES)  # A held call is recorded after the answer.
            return world.lines(), world
        ways = {"the hook program while Python owns the tables": (pythons, lambda world: world.run_program),
                "the hook program and a core": (with_core, lambda world: world.run_program),
                "sessions from before the core": (with_core, lambda world: world.run_python),
                "no core runs": (alone, lambda world: world.run_program),
                "no core runs, sessions from before it": (alone, lambda world: world.run_python)}
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            expected = pool.submit(self.expected)
            runs = {name: pool.submit(way, self.world(name), run) for name, (way, run) in ways.items()}
            expected, agents = expected.result()
            self.assertEqual(agents, [("Explore", "Finished", "/a.jsonl", LONG)])
            self.assertEqual(len(expected), LINES)
            for name, run in runs.items():
                found, world = run.result()
                with self.subTest(name):
                    self.assertEqual([plain(line) for line in found], expected)
                    self.assertEqual(world.rows(AGENTS), agents)  # The whole reply, which the log cuts.
                    if ways[name][0] is pythons:
                        self.assertEqual(world.rows("SELECT name FROM sqlite_master WHERE name LIKE 'core%'"), [])
                    else:
                        self.assertEqual(world.waiting(), 0)
                    self.assertNotIn("private", "".join(
                        path.read_text() for path in (world.home / "events").iterdir()).replace("/private/var", ""))

    def test_an_interrupt_says_whether_a_queued_prompt_was_taken(self):
        """The hook reads it in Claude's transcript, and only numbers and times go on from there."""
        def played(world, run):
            states, path = [], world.home / "transcript.jsonl"
            path.touch()

            def queue(operation):
                at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
                with path.open("a") as file:
                    file.write(json.dumps(dict(type="queue-operation", operation=operation, timestamp=at, content="private")) + "\n")
            run(named("Stop", last_assistant_message="Done."), "t-1")  # The terminal said Working.
            for taken in (True, False):
                for reason in ("stop", "permission_denied"):
                    for event in (named("UserPromptSubmit", prompt="private"), bash("make"), named("UserPromptSubmit", prompt="private"),
                                  named("UserPromptSubmit", prompt="<task-notification>private")):
                        run(event, "t-1")
                    queue("enqueue")
                    if taken:
                        queue("remove")
                    run(call("Bash", {}, "PostToolUse"), "t-1")
                    run(bash("make"), "t-1")
                    run(named("Interrupt", reason=reason, transcript_path=str(path), queue="private", notice="private"), "t-1")
                    world.until(lambda: any(line["event"].get("reason") == reason for line in world.lines()[1 + len(states) * 8:]))
                    states.append(world.rows("SELECT state FROM activity WHERE id='t-1'")[0][0])
                    run(named("Stop", last_assistant_message="Done."), "t-1")
                    if not taken:
                        queue("dequeue")
            return states

        def one(world, ready, run):
            core = ready(world)
            states = played(world, run(world))
            if core:
                core.communicate(timeout=30)
            return states, world.logged(33), "".join(path.read_text() for path in (world.home / "events").iterdir())
        program, python = (lambda world: world.run_program), (lambda world: world.run_python)
        ways = {"Python": (lambda _: None, python), "the hook program while Python owns the tables": (lambda _: None, program),
                "the hook program and a core": (lambda world: world.serve(), program),
                "sessions from before the core": (lambda world: world.serve(), python),
                "no core runs": (lambda world: world.owned(), program)}
        with concurrent.futures.ThreadPoolExecutor(5) as pool:
            runs = {name: pool.submit(one, self.world(name), *way) for name, way in ways.items()}
            for name, run in runs.items():
                with self.subTest(name):
                    states, lines, text = run.result()
                    self.assertEqual(states, ["Ready", "Ready", "Working", "Working"])
                    found = [line["event"].get("queue") for line in lines if line["event"]["hook_event_name"] == "Interrupt"]
                    self.assertEqual([(queue["waiting"], queue["entered"], queue["left"]) for queue in found], [(0, 1, None)] * 2 + [(1, 1, None)] * 2)
                    self.assertEqual([line["event"].get("notice") for line in lines if line["event"]["hook_event_name"] == "UserPromptSubmit"],
                                     [None, None, True] * 4)
                    self.assertNotIn("private", text.replace("/private/var", ""))

    # Events that never come through `meridian hook`.

    def test_antigravity_and_opencode_events_have_pythons_line_too(self):
        tool = dict(toolCall=dict(name="run_command", args=dict(CommandLine="private", toolSummary=LONG)))
        key_command = dict(toolCall=dict(name="run_command", args=dict(CommandLine=hook.KEY_COMMANDS[0])))
        agy = [("l", dict(hookEventName=name, **fields)) for name, fields in (
            ("SessionStart", {}), ("PreInvocation", dict(invocationNum=0, lastUserInput="private")), ("PreToolUse", tool),
            ("PostToolUse", tool), ("PreToolUse", key_command), ("PreInvocation", dict(invocationNum=1)),
            ("SessionStart", dict(rootConversationId="parent")), ("Stop", dict(terminationReason="NO_TOOL_CALL", fullyIdle=True)))]
        agy.append(("another", dict(hookEventName="SessionStart")))
        reports = [("now", dict(state=state, detail=LONG, prompt=prompt, failed=failed)) for state, prompt, failed in (
            ("Working", "private", False), ("Needs you", None, False), ("Review", None, False), ("Needs you", None, True))]
        reports.append(("earlier", dict(state="Working", detail="Busy")))

        def run(world):
            with contextlib.closing(sqlite3.connect(world.home / "activity.sqlite")) as db, db:
                for key, provider in (("t-a", "agy"), ("t-o", "opencode")):
                    db.execute("INSERT INTO workstream_terminals VALUES (?,?,?,'T')", (key, key, provider))
                    db.execute("INSERT INTO activity VALUES (?,'c','Ready','Ready.',NULL)", (key,))
                db.execute("INSERT INTO agy_terminals (id,launch,pid,turns,folder) VALUES ('t-a','l',NULL,0,'/work')")
                streams.manager_store.set_setting(db, "opencode_launch:t-o", "now")
            for launch, event in agy:
                yield subprocess.run(["/usr/bin/python3", str(hook.ROOT / "Sources/streams.py"), "agy-hook"], timeout=60,
                                     input=json.dumps(dict(event, conversationId="c")).encode(), capture_output=True,
                                     env=dict(world.env, MERIDIAN_TERMINAL="t-a", MERIDIAN_AGY_LAUNCH=launch))
            for launch, message in reports:
                yield subprocess.run(["/usr/bin/python3", str(hook.ROOT / "Sources/streams.py"), "opencode-event", "t-o", "c", launch],
                                     input=json.dumps(message).encode(), capture_output=True, env=world.env, timeout=60)
        python, core, alone = self.world("python"), self.world("core"), self.world("alone")
        core.serve()
        alone.owned()
        with concurrent.futures.ThreadPoolExecutor(3) as pool:
            for done in pool.map(lambda world: list(run(world)), (python, core, alone)):
                self.assertEqual([result.returncode for result in done], [0] * 14, [result.stderr for result in done])
        expected = [plain(line) for line in python.lines()]
        self.assertEqual(len(expected), 14)
        self.assertEqual([line.get("skipped") for line in expected].count("event"), 2)
        self.assertIn("untrusted", expected[0])
        for world in (core, alone):
            for line, one in zip(world.logged(14), expected):
                self.assertEqual(plain(line), one, world is core)
            self.assertEqual(len(world.lines()), 14)
            self.assertNotIn("private", json.dumps(world.lines()))

    def test_a_recorded_change_has_pythons_line_too(self):
        """Every command with a `bridge`, once as it changes the rows and once where it changes nothing."""
        writes = streams.activity_writes

        def run(world):
            with patch.object(streams, "ROOT", world.home), patch.dict(os.environ, HOME=str(world.user)), \
                 contextlib.closing(streams.database()) as db:
                with db:
                    db.execute("INSERT INTO workstream_terminals VALUES ('t-g','t-g','agy','T')")
                    db.execute("INSERT INTO linear_questions (ask,comment,reply) VALUES (7,'c','Yes.')")
                    db.execute("INSERT INTO linear_stopped_questions VALUES (7,'sid','Which?')")
                for _ in range(2):
                    writes.open_terminal(db, "t-n", LONG, "s", "/t.jsonl", bridge=streams)
                writes.open_terminal(db, "t-n", "Another.", keep=True, bridge=streams)
                writes.reviewing(db, "t-1", "sid", "Meridian is reviewing.", bridge=streams)
                writes.claude_state(db, "t-1", "sid", dict(hook_event_name="Stop"), "Needs you", "Which?", True)
                for _ in range(2):
                    writes.linear_reply(db, "t-1", 7, bridge=streams)
                writes.codex_thread(db, "t-2", "thread", bridge=streams)
                writes.codex_state(db, "t-2", "thread", "Needs you", "Overloaded.", True, bridge=streams)
                writes.codex_empty(db, "t-2", bridge=streams)
                writes.codex_waiting(db, "t-2", "Waiting.", bridge=streams)
                writes.opencode_started(db, "t-o", "s", "Working", bridge=streams)
                writes.vanished(db, [("t-o", "s", None), ("t-1", "sid", None)], contextlib.nullcontext, bridge=streams)
                writes.agy_started(db, "t-g", "l", "/work", True, bridge=streams)
                with db:
                    db.execute("INSERT OR REPLACE INTO activity VALUES ('t-g','c','Working','Busy.',NULL)")
                writes.agy_asks(db, "t-g", "Working", "Busy.", bridge=streams)
                writes.agy_answered(db, "t-g", bridge=streams)
                writes.agy_canceled(db, "t-g", "l", 0, bridge=streams)
                writes.open_reviewer(db, "t-r", "t-1", "codex", "Codex", bridge=streams)
                writes.to_shell(db, "t-r", bridge=streams)
                writes.remove_terminal(db, "t-r", bridge=streams)
        python, core = self.world("python"), self.world("core")
        core.serve()
        run(python)
        run(core)
        expected = [plain(line) for line in python.lines()]
        self.assertEqual({line["source"] for line in expected}, {
            "open-terminal", "manager", "linear-reply", "codex", "opencode", "vanished", "agy", "review-terminal", "exit-terminal",
            "add-terminal"})
        self.assertEqual([plain(line) for line in core.logged(len(expected))], expected)

    def test_a_change_inside_a_hook_is_in_the_line_of_its_event(self):
        """Except the line about a review, which the terminal's other events find meanwhile."""
        writes, stop = streams.activity_writes, named("Stop", last_assistant_message="Done.")

        def run(world):
            with patch.object(streams, "ROOT", world.home), patch.dict(os.environ, HOME=str(world.user)), \
                 contextlib.closing(streams.database()) as db, writes.handling("t-1"):
                with db:
                    db.execute("INSERT INTO linear_questions (ask,comment,reply) VALUES (7,'c','Yes.')")
                    db.execute("INSERT INTO linear_stopped_questions VALUES (7,'sid','Which?')")
                with event_log.Entry(streams, "claude", "t-1", "sid", stop, event_log.CLAUDE):
                    writes.reviewing(db, "t-1", "sid", "Meridian is reviewing.", bridge=streams)
                    writes.claude_state(db, "t-1", "sid", stop, "Needs you", "Which?", True)
                    writes.opencode_started(db, "t-1", "sid", "Working", bridge=streams)
                    writes.opencode_started(db, "t-2", "s", "Working", bridge=streams)
                    writes.claude_state(db, "t-1", "sid", stop, "Needs you", "Which?", True)
                writes.linear_reply(db, "t-1", 7, bridge=streams)  # The hook goes on, and its event is over.
        python, core = self.world("python"), self.world("core")
        core.serve()
        run(python)
        run(core)
        expected = [plain(line) for line in python.lines()]
        self.assertEqual([(line["terminal"], line.get("source")) for line in expected],
                         [("t-1", "manager"), ("t-2", "opencode"), ("t-1", None), ("t-1", "linear-reply")])
        self.assertEqual([plain(line) for line in core.logged(4)], expected)

    # Nobody answers, and nobody is there.

    EVENTS = [("t-1", named("Notification", message="Permission?")), ("t-1", bash(hook.KEY_COMMANDS[0])), ("t-q", bash("make")),
              ("t-1", named("UserPromptSubmit", prompt="Go")), ("t-1", named("Stop", last_assistant_message="Done."))]

    def test_an_event_that_a_silent_core_never_took_has_one_line(self):
        self.owned()
        core = self.core(lambda message: None)
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            for key, event in self.EVENTS:
                list(pool.map(lambda run: run(event, key), (self.run_program, self.run_python)))
        self.assertEqual(self.lines(), [])
        core.close()
        (self.home / "core.sock").unlink()
        self.serve()
        lines = self.logged(10)
        self.assertEqual(sorted(line["event"]["hook_event_name"] for line in lines), sorted(
            2 * ["Notification", "PreToolUse", "PreToolUse", "UserPromptSubmit", "Stop"]))
        self.assertEqual(["failed" in line for line in lines], [False] * 10)
        self.assertEqual((self.spooled(), self.waiting()), ([], 0))

    def test_an_event_that_the_core_took_without_an_answer_has_one_line(self):
        """The core is stopped while the hook waits, and comes to the event later: it has it twice then."""
        core = self.serve()
        for number, (key, event) in enumerate(self.EVENTS, 1):
            core.send_signal(signal.SIGSTOP)
            try:
                self.run_program(event, key)
            finally:
                core.send_signal(signal.SIGCONT)
            # The line is in the file before the core notes that. Stopped in between, it would keep the database locked, and the
            # next hook would fail on that (scripts/probes/core_stopped_lock.py).
            self.until(lambda: len(self.lines()) == number and self.waiting() == 0)
        lines = self.logged(5)
        self.assertEqual([line["event"]["hook_event_name"] for line in lines],
                         ["Notification", "PreToolUse", "PreToolUse", "UserPromptSubmit", "Stop"])
        self.assertEqual((["failed" in line for line in lines], self.spooled(), self.waiting()), ([False] * 5, [], 0))

    def test_an_event_whose_python_cannot_start_has_one_line(self):
        (self.root / "empty").mkdir()
        program = self.bundle("bare", self.root / "empty")
        self.owned()
        for key, event in self.EVENTS:
            self.run_program(event, key, program=program)
        self.serve()
        self.assertEqual([line["event"]["hook_event_name"] for line in self.logged(5)],
                         ["Notification", "PreToolUse", "PreToolUse", "UserPromptSubmit", "Stop"])

    # A hook is killed before its row is written.

    KILLED = [(named("UserPromptSubmit", prompt="Go"), ("Working", "Claude is working on your request."), None),
              (named("StopFailure", error_details="Overloaded."), ("Needs you", "Overloaded."), None),
              (named("SessionStart", source="resume"), ("Ready", "Claude is ready for a prompt."), None),
              (named("SessionStart", source="compact"), ("Working", "Busy"), ("sid", "Reading a.md")),
              # What a Stop means only Python can say, from the reply. The terminal stays as it was, as before.
              (named("Stop", last_assistant_message="Done."), ("Working", "Busy"), ("sid", "Reading a.md"))]

    def left(self, event, state, tool):
        """The one line and the rows that a killed hook leaves."""
        line, = self.logged(1)
        self.assertEqual((line["event"]["hook_event_name"], line["failed"]), (event["hook_event_name"], "Killed"))
        self.assertNotIn("seconds", line)
        self.assertEqual((line["before"]["activity"][1:3], line["before"]["tool"]), (["Working", "Busy"], ["sid", "Reading a.md"]))
        self.assertEqual((line["after"]["activity"][1:3], line["after"]["tool"]), (list(state), tool and list(tool)))
        self.assertEqual(self.rows("SELECT state,detail FROM activity WHERE id='t-1'"), [state])
        self.assertEqual(self.rows("SELECT session,phrase FROM manager_tools WHERE terminal='t-1'"), [tool] if tool else [])
        self.assertEqual((self.spooled(), self.waiting()), ([], 0))

    def busy(self):
        world = self.world("killed")
        core = world.serve()
        world.rows("DELETE FROM manager_tools")
        world.rows("INSERT INTO manager_tools VALUES ('t-1','sid','Reading a.md',0)")
        return world, core

    def each_killed(self, kill):
        """`kill(world, core, event)` for each event in a home of its own, all at the same time."""
        def run(case):
            event, state, tool = case
            world, core = self.busy()
            kill(world, core, event)
            world.left(event, state, tool)
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            for (event, *_), done in zip(self.KILLED, [pool.submit(run, case) for case in self.KILLED]):
                with self.subTest(event["hook_event_name"]):
                    done.result()

    def test_a_hook_killed_before_the_core_has_read_its_event(self):
        def kill(world, core, event):
            """The test stands between the two: it kills the hook once the whole event has left it, and only then hands
            the event to the core, whose client is gone before it reads."""
            path, aside = world.home / "core.sock", world.home / "aside.sock"
            path.rename(aside)
            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(str(path))
                listener.listen()
                process = subprocess.Popen([str(world.program), "hook", "t-1", "sid"], env=world.env,
                                           stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
                process.stdin.write(json.dumps(event).encode())
                process.stdin.close()
                peer, sent = listener.accept()[0], b""
                while sent.count(b"\n") < 2:
                    sent += peer.recv(65536)
                process.kill()
                process.wait(30)
                peer.close()
            core.send_signal(signal.SIGSTOP)
            try:
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(str(aside))
                    client.sendall(sent)
            finally:
                core.send_signal(signal.SIGCONT)
            aside.replace(path)
        self.each_killed(kill)

    def test_a_hook_killed_before_python_has_written(self):
        dying = self.root / "dying"
        dying.mkdir()
        (dying / "streams.py").write_text(f"""import os, signal, sys
sys.path.insert(0, {str(hook.ROOT / "Sources")!r})
import streams
streams._hook = lambda *_: os.kill(os.getpid(), signal.SIGKILL)
streams.main(*sys.argv[1:])
""")
        program = self.bundle("dying-app", dying)
        self.each_killed(lambda world, _, event: self.assertNotEqual(world.run_program(event, program=program).returncode, 0))
        # As a session from before the core runs it.
        self.each_killed(lambda world, _, event: self.assertNotEqual(
            world.run_python(event, bridge=dying / "streams.py").returncode, 0))

    # What the log is.

    def test_only_the_owner_reads_it_whatever_the_umask_is(self):
        def loose():
            os.umask(0)
        for running in (True, False):
            with self.subTest(core=running):
                world = self.world("loose")
                world.owned()
                if running:
                    core = subprocess.Popen([str(world.program), "serve"], env=world.env, stdin=subprocess.PIPE, preexec_fn=loose)
                    self.addCleanup(core.communicate, timeout=30)
                    world.until(lambda: world.status() == "Running\n")
                subprocess.run([str(world.program), "hook", "t-1", "sid"], env=world.env, preexec_fn=loose,
                               input=json.dumps(self.NOTIFICATION).encode(), check=True)
                self.assertEqual(len(world.logged(1)), 1)
                file, = (world.home / "events").iterdir()
                self.assertEqual((file.stat().st_mode & 0o777, file.parent.stat().st_mode & 0o777), (0o600, 0o700))

    NOTIFICATION = named("Notification", message="Permission?")

    def test_it_can_be_turned_off(self):
        """For the agent, whose hooks have its environment, and for the core."""
        self.serve()
        for run in (self.run_program, self.run_python):
            with patch.dict(self.env, MERIDIAN_EVENT_LOG="0"):
                for key, event in self.EVENTS:
                    run(event, key)
        self.assertEqual((self.logged(0), self.waiting()), ([], 0))
        world = self.world("off")
        world.serve(MERIDIAN_EVENT_LOG="0")
        for run in (world.run_program, world.run_python):
            for key, event in self.EVENTS:
                run(event, key)
        self.assertEqual((world.logged(0), world.waiting()), ([], 0))
        self.assertEqual(world.rows("SELECT state FROM activity WHERE id='t-1'"), [("Review",)])

    # The switch, while a hook runs.

    def halted(self, event, place="agent_context", program=True):
        """The real bridge as a hook of its own, which waits in the function `place` until the file `go` is there.
        `program`: behind `meridian hook`, and not as a session from before the core runs it."""
        slow = self.root / "slow"
        slow.mkdir()
        (slow / "streams.py").write_text(f"""import os, sys, time
sys.path.insert(0, {str(hook.ROOT / "Sources")!r})
import streams
whole = streams.{place}
def halt(*given):
    open(os.environ["HOME"] + "/building", "w").close()
    while not os.path.exists(os.environ["HOME"] + "/go"):
        time.sleep(0.01)
    return "" if {place!r} == "agent_context" else whole(*given)
streams.{place} = halt
streams.main(*sys.argv[1:])
""")
        command = [str(self.bundle("slow-app", slow))] if program else ["/usr/bin/python3", str(slow / "streams.py")]
        process = subprocess.Popen([*command, "hook", "t-1", "sid"], env=self.env,
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stderr.close)
        process.stdin.write(json.dumps(event).encode())
        process.stdin.close()
        self.until((self.user / "building").exists)
        self.assertTrue((self.user / "building").exists())
        return process

    def ask(self, owner):
        (self.home / "activity-owner").write_text(owner + "\n")

    def refuse(self):
        """A core that starts although the tables shall be Python's: it makes the switch and ends."""
        self.assertNotEqual(subprocess.run([str(self.program), "serve"], env=self.env, stdin=subprocess.DEVNULL,
                                           capture_output=True, timeout=30).returncode, 0)

    def test_a_hook_that_begins_with_the_core_and_ends_with_python_has_one_line(self):
        prompts = [line for line in self.expected()[0] if line["event"]["hook_event_name"] == "UserPromptSubmit"]
        self.assertEqual(len(prompts), 4)
        expected = prompts[0]
        for killed in (False, True):
            with self.subTest(killed=killed):
                world = self.world("switch")
                core = world.serve()
                process = world.halted(named("UserPromptSubmit", prompt="Go"))
                world.ask("python")
                core.communicate(timeout=30)
                world.refuse()
                self.assertEqual(world.lines(), [])
                if killed:
                    process.kill()
                (world.user / "go").touch()
                self.assertEqual(process.wait(30), -signal.SIGKILL if killed else 0)
                # The line stays in the one place that knows whether it was written. A core that starts moves it.
                self.assertEqual((world.lines(), world.waiting()), ([], 1))
                world.refuse()  # The app tries again and again.
                world.refuse()
                line, = world.lines()
                self.assertEqual(line.get("failed"), "Killed" if killed else None)
                self.assertEqual(line["before"]["activity"], ["sid", "Working", "Busy", None])
                self.assertEqual(line["after"]["activity"], expected["after"]["activity"][:3] + [None])
                self.assertEqual(world.waiting(), 0)

    def test_a_hook_that_begins_with_python_and_ends_with_the_core_has_one_line(self):
        process = self.halted(named("UserPromptSubmit", prompt="Go"))
        self.serve()
        (self.user / "go").touch()
        self.assertEqual(process.wait(30), 0)
        line, = self.logged(1)
        self.assertEqual((line["before"]["activity"][1], line["after"]["activity"][1]), ("Working", "Working"))
        self.assertEqual(line["after"]["activity"][2], "Claude is working on your request.")
        self.assertNotIn("failed", line)
        # The core wrote it, so that nobody else can have.
        self.assertEqual(self.rows("SELECT line FROM core_log WHERE id IS NOT NULL"), [(None,)])

    def test_python_does_not_repeat_what_the_core_has_applied(self):
        """The tables are given back while a hook runs, and by the time it goes on the terminal shows a newer event."""
        prompt, notice = named("UserPromptSubmit", prompt="Go"), self.NOTIFICATION
        working, asking = ("Working", "Claude is working on your request."), ("Needs you", "Permission?")
        subagent = named("SubagentStart", agent_id="a", agent_type="Explore"), named("SubagentStop", agent_id="a")
        for name, first, place, program, shown, second, newer in (
                ("its state", prompt, "checkpoints.boundary", True, working, notice, asking),
                ("its state, from before the core", prompt, "checkpoints.boundary", False, working, notice, asking),
                ("all of it, from before the core", notice, "_hook", False, asking, prompt, working),
                ("a subagent, from before the core", subagent[0], "_hook", False, ("Working", "Busy"), subagent[1], ("Working", "Busy"))):
            with self.subTest(name):
                world = self.world("repeated")
                core = world.serve()
                process = world.halted(first, place, program)
                state = "SELECT state,detail FROM activity WHERE id='t-1'"
                self.assertEqual(world.rows(state), [shown])
                world.ask("python")
                core.communicate(timeout=30)
                world.refuse()
                self.assertEqual(world.run_program(second).returncode, 0)
                before = world.rows(state), world.rows(AGENTS)
                self.assertEqual(before[0], [newer])
                (world.user / "go").touch()
                self.assertEqual((process.wait(30), process.stderr.read()), (0, b""))
                self.assertEqual((world.rows(state), world.rows(AGENTS)), before)
                world.refuse()
                self.assertEqual(sorted(line["event"]["hook_event_name"] for line in world.lines()),
                                 sorted(event["hook_event_name"] for event in (first, second)))


if __name__ == "__main__":
    unittest.main()
