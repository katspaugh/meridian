"""Every write to a terminal's activity rows reaches the event log: as part of a hook's Entry, or as a recorded change.

The first class reads the sources, the second drives a terminal of each provider and checks that its lines join up."""
import ast
import collections
import contextlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

import test_workstream_terminals as fixture

streams = fixture.streams
agy_session, codex_session, event_log = streams.agy_session, streams.codex_session, streams.event_log
SOURCES = Path(__file__).resolve().parents[1] / "Sources"

RECORDED = ("activity", "activity_reasons", "manager_tools", "agents")
# The tables that move to the core together: all of them are written in one module.
MOVING = (*RECORDED, "agent_errors", "agent_sessions", "codex_children", "agy_terminals", "workstream_terminals",
          "closed_terminals")
# The migration fills the new table of reasons in the transaction that creates it, so nobody has read it before.
MIGRATION = {"activity_schema.version_2"}
# Attributes of a value the scan cannot follow that have a writer's name and are something else, by function.
NAMESAKES = {("substreams", "trace", "record")}  # The app's log.
VERB = r"\b(?:INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM)"
WRITE = re.compile(VERB + r"\s+(?:main\.)?[\"'`\[]?(\w+)", re.I)
UNNAMED = re.compile(VERB + r"\s*[\"'`\[]?$")  # Capitals only: a sentence may end with "update".

Statement = collections.namedtuple("Statement", "table module function line guards")
Use = collections.namedtuple("Use", "module function line guards")  # function None: outside any function.


class Code:
    """The SQL writes in the sources, and where each function is used. `guards` are the lines of the `with` statements
    around a place, inside its function, that record: `event_log.change` or `event_log.Entry`."""
    def __init__(self, sources):
        self.trees = {name: ast.parse(text) for name, text in sources.items()}
        self.functions = {(module, node.name) for module, tree in self.trees.items() for node in tree.body
                          if isinstance(node, ast.FunctionDef)}
        self.statements, self.uses, self.unnamed, self.changes = [], collections.defaultdict(list), [], []
        for module, tree in self.trees.items():
            self.imports = {}
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    self.imports.update({name.asname or name.name: name.name for name in node.names})
                elif isinstance(node, ast.ImportFrom):
                    self.imports.update({name.asname or name.name: (node.module, name.name) for name in node.names})
            self.visit(tree, module, None, ())

    def visit(self, node, module, function, guards):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            # A function inside another counts as part of it, but may run after the `with` it is written in.
            function, guards = function or getattr(node, "name", None), ()
            if not isinstance(node, ast.Lambda) and ast.get_docstring(node):
                node.body = node.body[1:]
        elif isinstance(node, ast.With):
            for item in node.items:
                self.visit(item, module, function, guards)
                if self.records(item.context_expr):
                    guards += (node.lineno,)
                    if item.context_expr.func.attr == "change":
                        self.changes.append((module, function, node.lineno))
            for child in node.body:
                self.visit(child, module, function, guards)
            return
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            for table in WRITE.findall(node.value):
                self.statements.append(Statement(table.lower(), module, function, node.lineno, guards))
            if UNNAMED.search(node.value):
                self.unnamed.append(f"{module}:{node.lineno}")
        elif isinstance(node, (ast.Name, ast.Attribute)):
            for used in self.resolve(node, module) if (module, function, getattr(node, "attr", "")) not in NAMESAKES else ():
                self.uses[used].append(Use(module, function, node.lineno, guards))
        for child in ast.iter_child_nodes(node):
            self.visit(child, module, function, guards)

    @staticmethod
    def records(call):
        return (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and call.func.attr in ("change", "Entry") and getattr(call.func.value, "id", "") == "event_log")

    def resolve(self, node, module):
        """The functions of these sources that a name may mean. An attribute of an unknown value may mean each one with
        that name."""
        if isinstance(node, ast.Name):
            known = self.imports.get(node.id)
            found = known if isinstance(known, tuple) else (module, node.id)
            return [found] if found in self.functions else []
        base = node.value
        if isinstance(base, ast.Name):
            owner = "streams" if base.id == "bridge" else self.imports.get(base.id)
            if isinstance(owner, str):
                return [(owner, node.attr)] if (owner, node.attr) in self.functions else []
        elif isinstance(base, ast.Attribute) and getattr(base.value, "id", "") == "bridge":
            return [(base.attr, node.attr)] if (base.attr, node.attr) in self.functions else []
        elif isinstance(base, (ast.Constant, ast.JoinedStr)):
            return []  # A method of a string.
        return [found for found in self.functions if found[1] == node.attr]

    def exposed(self, place, without=None, seen=()):
        """A way to run this place that no Entry or change is around, as the functions passed through, or None. The
        change at `without`, a module and a line, counts as removed."""
        if any((place.module, line) != without for line in place.guards):
            return None
        name = place.module, place.function
        if place.function is None or name not in self.uses:
            return [f"{place.module}.{place.function}:{place.line}"]
        if name in seen:
            return None  # Its other uses decide.
        for use in self.uses[name]:
            way = self.exposed(use, without, seen + (name,))
            if way:
                return way + [f"{place.module}.{place.function}:{place.line}"]
        return None

    def unrecorded(self, without=None):
        return [f"{item.table}: " + " > ".join(way) for item in self.statements
                if item.table in RECORDED and f"{item.module}.{item.function}" not in MIGRATION
                for way in [self.exposed(item, without)] if way]


class WriterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code = Code({path.stem: path.read_text() for path in sorted(SOURCES.glob("*.py"))})

    def test_every_write_is_recorded(self):
        found = self.code.unrecorded()
        self.assertEqual(found, [], "wrap the write in event_log.change:\n" + "\n".join(found))
        self.assertEqual(self.code.unnamed, [], "name the table in the statement, so that this test can read it")
        self.assertGreater(sum(item.table in RECORDED for item in self.code.statements), 25)

    def test_removing_any_change_is_noticed(self):
        for module, function, line in self.code.changes:
            with self.subTest(f"{module}.{function}:{line}"):
                found = self.code.unrecorded(without=(module, line))
                if function == "reviewing":
                    self.assertEqual(found, [])  # Only a hook calls it. That it has its own line is tested below.
                else:
                    self.assertTrue(found)
        self.assertEqual({(module, function) for module, function, _ in self.code.changes}, {
            ("activity_writes", name) for name in (
                "remove_terminal", "open_terminal", "to_shell", "vanished", "open_reviewer", "reviewing", "linear_reply",
                "codex_thread", "codex_state", "codex_empty", "codex_waiting", "opencode_started", "agy_started", "agy_asks",
                "agy_answered", "agy_canceled")})

    def test_no_change_starts_inside_another(self):
        """The outer one has the write lock, so an inner one with its own connection would wait for it in vain."""
        changes = {(module, line) for module, _, line in self.code.changes}
        inside = {used for used, uses in self.code.uses.items() for use in uses
                  if any((use.module, line) in changes for line in use.guards)}
        while True:
            more = {used for used, uses in self.code.uses.items() for use in uses if (use.module, use.function) in inside}
            if more <= inside:
                break
            inside |= more
        self.assertEqual(inside & {(module, function) for module, function, _ in self.code.changes}, set())

    def test_one_module_writes_the_moving_tables(self):
        found = [f"{item.module}.{item.function}:{item.line}: {item.table}" for item in self.code.statements
                 if item.table in MOVING and item.module != "activity_writes"
                 and f"{item.module}.{item.function}" not in MIGRATION]
        self.assertEqual(found, [], "make it a command of activity_writes:\n" + "\n".join(found))
        written = {item.table for item in self.code.statements if item.module == "activity_writes"
                   # The notes that a prompt was queued, and in which turn, whose turn an Interrupt ended, and when Claude asked.
                   and (item.function, item.table) not in {(name, "manager_settings") for name in (
                       "claude_tool", "_turn", "_note_interrupted", "claude_state")}}
        # And nothing else but the core's notes of when a state was written and a turn began. "set" is from DO UPDATE SET, "of" from a trigger.
        self.assertEqual(written - {"set", "of"}, {*MOVING, "core_turns"})
        self.assertEqual({item.function for item in self.code.statements if item.table == "core_turns"}, {"_note_states", "_began"})

    def test_every_command_is_a_transaction_of_its_own(self):
        """A function that writes is a command, or a part of commands that no other module uses."""
        tree = self.code.trees["activity_writes"]
        commands = {node.name for node in tree.body if isinstance(node, ast.FunctionDef)
                    and any(getattr(item, "id", "") == "command" for item in node.decorator_list)}
        parts = {item.function for item in self.code.statements if item.module == "activity_writes"} - commands
        self.assertEqual(parts, {"remember_reason", "record_error", "_agy_show", "_note_states", "_began", "_note_interrupted", "_turn"})
        for part in parts:
            users = {(use.module, use.function) for use in self.code.uses["activity_writes", part]}
            around = {"writing"} if part == "_note_states" else commands | parts  # The transaction of every command.
            self.assertEqual(users - {("activity_writes", name) for name in around}, set(), part)
        nested = {(use.function, name) for name in commands for use in self.code.uses["activity_writes", name]
                  if use.module == "activity_writes"}
        self.assertEqual(nested, set())  # A command commits what was written before it.
        for node in tree.body:
            if getattr(node, "name", None) in commands:
                opened = [item for item in ast.walk(node) if isinstance(item, ast.With)]
                outside = [f"{node.name}:{item.lineno}" for item in ast.walk(node) if isinstance(item, ast.Constant)
                           and isinstance(item.value, str) and WRITE.search(item.value) and item.value != ast.get_docstring(node, False)
                           and not any(block.lineno <= item.lineno <= block.end_lineno for block in opened)]
                self.assertEqual(outside, [])

    def test_the_scan_finds_each_kind_of_writer(self):
        code = Code({
            "store": 'def save(db):\n    db.execute("update activity set state=1")\n'
                     'def forget(db):\n    db.execute(f"DELETE FROM agents WHERE id={1}")\n'
                     'def label(db):\n    """INSERT INTO activity: only words."""\n    db.execute("UPDATE activity_log SET a=1")\n'
                     'def named(db, table):\n    db.execute(f"UPDATE {table} SET a=1")\n',
            "streams": 'import event_log\nimport store\n'
                       'def main(bridge, db):\n'
                       '    with event_log.change(bridge, "x", "k") as db:\n        store.save(db)\n'
                       '        later = lambda: store.forget(db)\n'
                       '    later()\n',
            "other": 'def run(bridge, thing):\n    thing.save()\n'})
        self.assertEqual(code.unrecorded(), ["activity: other.run:2 > store.save:2",
                                             "agents: streams.main:6 > store.forget:4"])
        self.assertEqual(code.unnamed, ["store:9"])


class Process:
    """A started program: `script` runs one step each time its supervisor looks whether it still runs."""
    def __init__(self, script=()):
        self.pid, self.returncode, self.script = os.getppid(), 0, iter(script)  # agy's hooks are children of agy.

    def poll(self):
        return next(self.script, 0)

    def terminate(self):
        pass

    def wait(self):
        return 0


class ContinuityTests(unittest.TestCase):
    PRIVATE = "s3cret"

    def setUp(self):
        self.env = fixture.WorkstreamTerminalsTests()
        self.env.setUp()
        self.addCleanup(self.env.doCleanups)
        self.root = self.env.root
        self.started, self.popen = [], subprocess.Popen
        for item in (patch.object(streams, "run", self.host), patch.object(streams, "session_host", return_value="host"),
                     patch.object(streams, "agent_context", return_value="Guide " + self.PRIVATE),
                     patch.object(streams.checkpoints, "baseline"), patch.object(streams.checkpoints, "boundary"),
                     patch.object(streams, "_capture_handoff", lambda key, session, detail, current: ("Review", detail)),
                     patch.object(streams.shutil, "which", lambda tool, **_: "/bin/" + tool),
                     patch.object(streams.shutil, "copyfile"),
                     patch.object(streams.time, "sleep"), patch.dict(os.environ, SHELL="/usr/bin/true")):
            item.start()
            self.addCleanup(item.stop)
        for name in ("MERIDIAN_EVENT_LOG", "OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT", "MERIDIAN_TERMINAL",
                     "MERIDIAN_AGY_LAUNCH"):
            os.environ.pop(name, None)

    def host(self, args, **_):
        if args[1:] == ["--version"]:
            return "2.1.0"
        self.started.append(args)
        self.env.live.add(Path(args[2]).name)
        return ""

    def main(self, *args, stdin=None):
        """One bridge call, then the check that its lines join up with the rows."""
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out), patch.object(sys, "stdin", io.StringIO(json.dumps(stdin))):
                streams.main(*args)
        finally:
            self.check()
        return out.getvalue().strip()

    def lines(self, key=None):
        return [line for path in sorted((self.root / "events").glob("*.jsonl"))
                for line in map(json.loads, path.read_text().splitlines()) if key in (None, line["terminal"])]

    def check(self):
        last = {}
        for line in self.lines():
            key = line["terminal"]
            rows = lambda side: {name: line[side][name] for name in ("activity", "reason", "tool")}
            self.assertEqual(rows("before"), last.get(key, dict(activity=None, reason=None, tool=None)), line)
            last[key] = rows("after")
        with streams.database() as db:
            for key, in db.execute("SELECT id FROM activity"):
                self.assertEqual(event_log.rows(db, key), last.get(key), "a change of the rows has no line")

    def add(self, provider):
        return self.main("add-terminal", self.env.parent["id"], provider, "Brief " + self.PRIVATE)

    def quit(self, key):
        self.env.live.discard(key)

    def vanish(self, key):
        """Its host is gone and the owner closes it while its row still says Working."""
        self.quit(key)
        self.main("close-terminal", key)
        self.main("list")
        self.assertEqual(self.lines(key)[-1]["source"], "vanished")
        self.assertEqual(self.lines(key)[-1]["after"]["activity"][1:3], ["Offline", "Terminal is no longer registered."])

    def told(self, key):
        """Who wrote each line and the state it left, without repeats."""
        found = []
        for line in self.lines(key):
            after = line["after"]["activity"]
            item = line.get("source") or line["provider"] + " event", after and after[1]
            if item not in found[-1:]:
                found.append(item)
        self.assertNotIn(self.PRIVATE, json.dumps(self.lines()))
        return found

    def test_claude(self):
        key = self.add("claude")
        transcript = self.root / "transcript.jsonl"

        def hook(name, **event):
            sid = self.lines(key)[-1]["after"]["activity"][0]
            self.main("hook", key, sid, stdin=dict(event, session_id=sid, hook_event_name=name,
                                                   transcript_path=str(transcript)))
        hook("SessionStart")
        hook("UserPromptSubmit", prompt=self.PRIVATE)
        hook("PreToolUse", tool_name="Bash", tool_input=dict(command=self.PRIVATE, description="List files"))
        hook("PermissionRequest", tool_name="Bash", tool_input=dict(command=self.PRIVATE))
        hook("PostToolUse", tool_name="Bash", tool_input=dict(command=self.PRIVATE), tool_response=self.PRIVATE)
        hook("SubagentStart", agent_id="a1", agent_type="Explore")
        hook("Stop", last_assistant_message="Done.")
        hook("StopFailure", error_details="Overloaded.")
        self.quit(key)
        transcript.write_text("")
        self.main("open", key)  # Resumes the conversation.
        hook("UserPromptSubmit", prompt=self.PRIVATE)
        transcript.unlink()
        self.vanish(key)
        event = "claude event"
        self.assertEqual(self.told(key), [
            ("open-terminal", "Ready"), (event, "Ready"), (event, "Working"), (event, "Needs you"), (event, "Working"),
            (event, "Review"), (event, "Needs you"), ("open-terminal", "Ready"), (event, "Working"), ("vanished", "Offline")])

    def test_an_agent_that_quits_leaves_a_shell(self):
        key = self.add("claude")
        self.main("terminal-run", key, "/usr/bin/true")
        self.assertEqual(self.told(key), [("open-terminal", "Ready"), ("exit-terminal", "Ready")])
        self.assertEqual(self.lines(key)[-1]["after"]["activity"], [None, "Ready", "Shell is ready.", None])
        # Closed by its shell's exit. Restarting an agent takes the mark away, and it opens again.
        with streams.database() as db:
            db.execute("DELETE FROM closed_terminals WHERE id=?", (key,))
        self.quit(key)
        self.main("open", key)
        self.quit(key)
        self.main("close-terminal", key)
        self.assertEqual(len(self.lines(key)), 2)  # The rows of a shell say the same each time.

    def test_shell(self):
        key = self.add("shell")
        self.quit(key)
        self.main("open", key)
        self.quit(key)
        self.main("close-terminal", key)
        self.main("list")
        self.assertEqual(self.told(key), [("open-terminal", "Ready")])

    def test_a_terminal_that_cannot_start_leaves_no_rows(self):
        with patch.object(streams, "run", side_effect=ValueError("No host.")), self.assertRaisesRegex(ValueError, "No host"):
            self.add("codex")
        opened, removed = self.lines()
        self.assertEqual((opened["source"], removed["source"], removed["after"]["activity"]),
                         ("open-terminal", "add-terminal", None))

    def test_opencode(self):
        key = self.add("opencode")

        def run():
            with patch.object(streams.opencode_session.os, "execvpe") as replaced:
                self.main("opencode-run", key)
            env = replaced.call_args.args[2]
            return lambda state, detail, **more: self.main(
                "opencode-event", key, env["MERIDIAN_OC_SESSION"], env["MERIDIAN_OC_LAUNCH"],
                stdin=dict(more, state=state, detail=detail))
        event = run()
        event("Working", "OpenCode is working.", prompt=self.PRIVATE)
        event("Working", "OpenCode: read")
        event("Needs you", "Overloaded.", failed=True)
        event("Working", "OpenCode is working.")
        event("Review", "Done.")
        event("Ready", "Turn interrupted.")
        self.quit(key)
        self.main("open", key)
        run()("Working", "OpenCode is working.")
        self.vanish(key)
        name = "opencode event"
        self.assertEqual(self.told(key), [
            ("open-terminal", "Ready"), ("opencode", "Working"), (name, "Working"), (name, "Needs you"), (name, "Working"),
            (name, "Review"), (name, "Ready"), ("opencode", "Working"), (name, "Working"), ("vanished", "Offline")])

    def codex(self, key, *steps):
        """Runs the real supervisor and observer over a thread that is in each of these conditions in turn."""
        test, waiting = self, list(steps)

        class Client:
            def __init__(self, path):
                pass

            def close(self):
                pass

            def call(self, method, params):
                if method == "thread/loaded/list":
                    test.check()
                    self.kind, self.turn, self.flags = waiting.pop(0)
                    if self.kind == "gone":
                        raise ConnectionError("Codex disconnected.")
                    return dict(data=["thread-1"])
                if method == "thread/read":
                    return dict(thread=dict(status=dict(type=self.kind, activeFlags=self.flags), cwd="/work",
                                            preview=test.PRIVATE))
                if self.turn is None:
                    raise ValueError("thread not materialized")
                return dict(data=[self.turn])

        def start(args, **options):
            if "app-server" in args:
                Path(args[-1][len("unix://"):]).touch()
                return Process([None] * 1000)
            if args[0] != "codex":
                return self.popen(args, **options)
            process = Process()
            process.poll = lambda: None if waiting else 0
            return process
        with patch.object(codex_session, "Client", Client), patch.object(codex_session.subprocess, "Popen", start):
            self.main("codex-run", key)

    def test_codex(self):
        key = self.add("codex")
        turn = lambda number, status, **more: dict(more, id=f"turn-{number}", status=status, items=[
            dict(type="agentMessage", text="Done."),
            dict(type="commandExecution", command=self.PRIVATE, exitCode=0, aggregatedOutput=self.PRIVATE)])
        busy = ("active", None, [])
        self.codex(key, ("idle", None, []), ("gone", None, []), busy, busy, ("active", None, ["waitingOnApproval"]), busy,
                   ("idle", turn(1, "completed"), []), ("idle", turn(1, "completed"), []), busy,
                   ("idle", turn(2, "interrupted"), []), busy,
                   ("idle", turn(3, "failed", error=dict(message="Overloaded.")), []))
        self.assertEqual(self.lines(key)[-1]["after"]["reason"], ["Overloaded.", "error"])
        self.assertIn("Waiting for Codex session: Codex disconnected.",
                      [line["after"]["activity"][2] for line in self.lines(key)])
        self.quit(key)
        self.main("open", key)
        self.codex(key, busy)
        self.vanish(key)
        self.assertEqual(self.told(key), [
            ("open-terminal", "Ready"), ("codex", "Ready"), ("codex", "Working"), ("codex", "Needs you"),
            ("codex", "Working"), ("codex", "Review"), ("codex", "Working"), ("codex", "Ready"), ("codex", "Working"),
            ("codex", "Needs you"), ("codex", "Working"), ("vanished", "Offline")])

    def agy(self, key, *steps):
        """Runs the real supervisor. Each step is a hook of the running agy, or a function, before its next look."""
        def script(env):
            for step in steps:
                self.check()
                if callable(step):
                    step()
                else:
                    name, event = step
                    event = dict(event, hookEventName=name, conversationId="conv")
                    with patch.dict(os.environ, MERIDIAN_TERMINAL=key, MERIDIAN_AGY_LAUNCH=env["MERIDIAN_AGY_LAUNCH"]), \
                            patch.object(sys, "stdin", io.StringIO(json.dumps(event))), \
                            contextlib.redirect_stdout(io.StringIO()):
                        streams.agy_hook()
                    self.check()
                yield None
        started = lambda args, **options: (Process(script(options["env"])) if args[0] == "agy" else
                                           self.popen(args, **options))
        with patch.object(agy_session.subprocess, "Popen", started), self.assertRaises(SystemExit):
            self.main("agy-run", key)

    def test_antigravity(self):
        key = self.add("agy")
        self.trusted = False

        def trust(value):
            return lambda: setattr(self, "trusted", value)

        def cancel():
            when = time.time() + 1
            stamp = time.strftime("I%m%d %H:%M:%S", time.localtime(when)) + ".%06d" % int(when % 1 * 1e6)
            with (self.root / "agy-logs" / (key + ".log")).open("a") as log:
                log.write(f"{stamp}     42 server.go:1] {agy_session.CANCELED}conv\n")
        call = dict(toolCall=dict(name="run_command", args=dict(CommandLine=self.PRIVATE, toolSummary="List files")))
        prompt = ("PreInvocation", dict(invocationNum=0, lastUserInput=self.PRIVATE))
        with patch.object(agy_session, "trusted", lambda folder: self.trusted):
            self.agy(key, ("SessionStart", {}), trust(True), prompt, ("PreToolUse", call), cancel,
                     prompt, ("PreToolUse", call), ("PostToolUse", call), ("Stop", dict(terminationReason="NO_TOOL_CALL")),
                     trust(False), trust(True))
            self.assertEqual(self.lines(key)[-1]["after"]["activity"][1], "Review")
            self.quit(key)
            self.main("open", key)
            self.agy(key, prompt)
        self.vanish(key)
        event = "agy event"
        self.assertEqual(self.told(key), [
            ("open-terminal", "Ready"), ("agy", "Needs you"), (event, "Needs you"), ("agy", "Ready"), (event, "Working"),
            ("agy", "Ready"), (event, "Working"), (event, "Review"), ("agy", "Needs you"), ("agy", "Review"),
            ("agy", "Ready"), (event, "Working"), ("vanished", "Offline")])
        canceled = next(line for line in self.lines(key) if line["after"]["activity"][2] == "Turn interrupted.")
        self.assertEqual((canceled["before"]["tool"] is None, canceled["after"]["tool"]), (False, None))

    def test_a_cancel_beside_the_next_turn_leaves_it_working(self):
        """The next turn starts while the cancel is written, and has to wait for it."""
        key, writes = self.add("agy"), streams.activity_writes
        with streams.database() as db:
            db.execute("INSERT INTO agy_terminals (id,launch,turns) VALUES (?,'launch',1)", (key,))
            db.execute("UPDATE activity SET state='Working',detail='Antigravity: List files' WHERE id=?", (key,))

        def prompt():
            with streams.database() as other:
                other.execute("UPDATE agy_terminals SET turns=2 WHERE id=?", (key,))
                other.execute("UPDATE activity SET state='Working',detail='Antigravity is working on your request.' WHERE id=?",
                              (key,))
        next_turn = threading.Thread(target=prompt)

        class Connection(sqlite3.Connection):
            def execute(self, statement, *values):
                if statement.startswith("UPDATE activity"):
                    next_turn.start()
                    next_turn.join(0.5)
                return super().execute(statement, *values)
        db = sqlite3.connect(self.root / "activity.sqlite", factory=Connection)
        self.addCleanup(db.close)
        with patch.dict(os.environ, MERIDIAN_EVENT_LOG="0"):
            writes.agy_canceled(db, key, "launch", 1, bridge=streams)
        next_turn.join()
        with streams.database() as db:
            self.assertEqual(db.execute("SELECT state,detail FROM activity WHERE id=?", (key,)).fetchone(),
                             ("Working", "Antigravity is working on your request."))

    def test_a_reviewer_terminal(self):
        stream = self.env.parent["id"]
        with streams.database() as db:
            streams.manager_store.set_setting(db, "paused", "0")
            streams.workstream_review.initialize(db)
            db.execute("INSERT INTO workstream_reviews (id,stream,owner,revision,packet,rules,created) "
                       "VALUES (1,?,?,'r','/packet','',1)", (stream, stream))
            db.execute("INSERT INTO workstream_reviewers (terminal,review,provider,model,status) "
                       "VALUES ('review-1',1,'codex','m','Queued')")
        streams.workstream_review.tick(streams)
        self.check()
        self.assertEqual(self.told("review-1"), [("review-terminal", "Working")])
        self.assertEqual(len(self.started), 1)

    def question(self):
        """A Claude terminal whose turn ended on a question that is also on Linear, where it has an answer. Returns the
        terminal, its question's number and a call of the bridge's Linear command."""
        key, stream = self.add("claude"), self.env.parent["id"]
        sid = self.lines(key)[-1]["session"]
        with streams.database() as db:
            ask = streams.manager_store.open_ask(db, stream, key, "Which one?", [], "")
            db.execute("INSERT INTO linear_questions (ask,comment,url) VALUES (?,'c','https://linear.example/c')", (ask,))
        answer = dict(comment=dict(children=dict(nodes=[dict(user=dict(name="Kim"), body=self.PRIVATE)])))
        return key, ask, lambda action: streams.linear.command(streams, action, [stream, str(ask)], lambda *_, **__: answer)

    def stop(self, key):
        asks = streams.manager.Outcome(None, "Needs you", "Which one?")
        with patch.object(streams.manager, "review", return_value=asks):
            self.main("hook", key, self.lines(key)[-1]["session"], stdin=dict(
                session_id=self.lines(key)[-1]["session"], hook_event_name="Stop", last_assistant_message="Which one?"))

    def shown(self, key):
        """The terminal's state and detail, and whether Linear's reply is saved."""
        with streams.database() as db:
            return (*db.execute("SELECT state,detail FROM activity WHERE id=?", (key,)).fetchone(),
                    db.execute("SELECT reply FROM linear_questions").fetchone()[0] is not None)

    def test_a_reply_on_linear(self):
        key, _, linear = self.question()
        self.stop(key)
        # Killed between the reply and the terminal's row: the app's next look at the reply writes the row.
        with patch.object(streams.activity_writes, "linear_reply", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            linear("linear-poll")
        self.assertEqual(self.shown(key), ("Needs you", "Which one?", True))
        linear("linear-deliver")
        self.check()
        self.assertEqual(self.shown(key), ("Review", "Linear reply received.", True))
        self.assertEqual(self.told(key)[-1], ("linear-reply", "Review"))

    def test_a_question_dismissed_beside_its_reply(self):
        """Right before or after the terminal's row is written, the owner dismisses the question."""
        write = streams.activity_writes.linear_reply
        for first in (True, False):
            with self.subTest(dismissed="before the row" if first else "after the row"):
                key, ask, linear = self.question()
                self.stop(key)

                def dismiss():
                    with streams.database() as db:
                        streams.manager_store.resolve_asks(db, ask_id=ask)

                def beside(*args, **options):
                    if first:
                        dismiss()
                    write(*args, **options)
                    if not first:
                        dismiss()
                with patch.object(streams.activity_writes, "linear_reply", beside):
                    linear("linear-poll")
                state, detail, saved = self.shown(key)
                self.assertEqual(detail == "Linear reply received.", saved, "the terminal and the reply disagree")
                with streams.database() as db:
                    db.execute("DELETE FROM linear_questions")

    def test_a_reply_that_comes_while_the_hook_writes_its_question(self):
        """The poll runs between the hook's note of the question and the terminal's row."""
        key, _, linear = self.question()
        write = streams.activity_writes.claude_state

        def between(db, *args, **options):
            db.commit()  # The command's own first step: the note is another process's to read from here.
            linear("linear-poll")
            write(db, *args, **options)
        with patch.object(streams.activity_writes, "claude_state", between):
            self.stop(key)
        self.assertEqual(self.shown(key), ("Review", "Linear reply received.", True))
        self.check()

    def test_a_late_reply_does_not_settle_a_newer_question(self):
        """The agent asks again in the same words before the first answer was handed to it."""
        key, _, linear = self.question()
        self.stop(key)
        with patch.object(streams.activity_writes, "linear_reply"):
            linear("linear-poll")
        with streams.database() as db:
            streams.manager_store.open_ask(db, self.env.parent["id"], key, "Which one?", [], "")
        self.stop(key)
        linear("linear-deliver")
        self.assertEqual(self.shown(key), ("Needs you", "Which one?", True))

    def test_a_question_that_is_gone_when_its_reply_comes(self):
        key, stream = self.add("claude"), self.env.parent["id"]
        with streams.database() as db:
            ask = streams.manager_store.open_ask(db, stream, key, "Which one?", [], "")
            db.execute("INSERT INTO linear_questions (ask,comment,url) VALUES (?,'c','https://linear.example/c')", (ask,))
        before = self.lines()

        def api(*_, **__):
            with streams.database() as db:
                db.execute("DELETE FROM manager_asks WHERE id=?", (ask,))
            return dict(comment=dict(children=dict(nodes=[dict(user=dict(name="Kim"), body="Keep it")])))
        streams.linear.command(streams, "linear-poll", [stream, str(ask)], api)
        with streams.database() as db:
            self.assertEqual(db.execute("SELECT reply FROM linear_questions").fetchall(), [(None,)])
        self.assertEqual(self.lines(), before)

    def test_the_managers_own_line_is_an_event_of_its_own(self):
        """The hook goes on for as long as the Manager thinks, and the prompt's notification finds the line meanwhile."""
        key = self.add("claude")
        sid = self.lines(key)[-1]["session"]
        with streams.database() as db:
            streams.manager_store.set_setting(db, "paused", "0")

        def send(name, **event):
            event.update(session_id=sid, hook_event_name=name)
            with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stdout(io.StringIO()):
                streams.main("hook", key, sid)

        def consult(*_, **__):
            send("Notification", notification_type="permission_prompt", message="Claude needs your permission.")
        with patch.object(streams.manager, "review", fixture.REVIEW), \
             patch.object(streams.manager.brain, "consult", consult):
            send("PermissionRequest", tool_name="Bash", permission_mode="auto", tool_input=dict(command=self.PRIVATE))
        opened, line, notification, request = self.lines(key)
        self.assertEqual((line["provider"], line["source"], line["event"], line["session"]), ("meridian", "manager", {}, sid))
        self.assertEqual(line["before"], opened["after"])
        self.assertEqual((line["after"]["activity"][1], line["after"]["reason"][1]), ("Working", "reviewing"))
        # It waits, on rows that only the line before it explains.
        self.assertEqual((notification["before"], notification["after"]), (line["after"], line["after"]))
        # The hook's own line still holds both of its sides.
        self.assertEqual((request["before"], request["after"]["activity"][1]), (opened["after"], "Needs you"))
        self.assertLess(request["time"], line["time"])
        self.assertNotIn(self.PRIVATE, json.dumps(self.lines()))


if __name__ == "__main__":
    unittest.main()
