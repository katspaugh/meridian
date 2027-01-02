import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Sources"))
import activity_writes
import agy_session
import codex_session
import core_binary
import core_client
import streams


def setUpModule():
    core_binary.build()


class CoreClientTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_a_command_answers(self):
        self.assertEqual(core_client.call(self.root, "core", "version"), {"call": 1})

    def test_an_unknown_command_says_so(self):
        for group, command in (("core", "nothing"), ("nothing", "version")):
            with self.assertRaisesRegex(ValueError, f"^meridian has no command {group} {command}.$"):
                core_client.call(self.root, group, command)

    def test_a_missing_binary_says_what_to_do(self):
        with patch.object(core_client, "program", return_value=self.root / "meridian"), \
                self.assertRaisesRegex(ValueError, "Install Meridian again"):
            core_client.call(self.root, "core", "version")

    def test_the_binary_is_never_another_versions(self):
        app = self.root / "Meridian.app/Contents"
        (app / "Resources").mkdir(parents=True)
        for file, expected in ((app / "Resources/core_client.py", app.resolve() / "Helpers/meridian"),
                               (core_binary.ROOT / "Sources/core_client.py", core_binary.ROOT / "core/target/debug/meridian")):
            with patch.object(core_client, "__file__", str(file)), patch.dict(os.environ):
                os.environ.pop("CARGO_TARGET_DIR", None)
                self.assertEqual(core_client.program(), expected)


class BeforeTheCoreTests(unittest.TestCase):
    def test_a_state_is_written_without_the_cores_tables(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(streams, "ROOT", Path(folder)), \
                patch.dict(os.environ, MERIDIAN_HOME=folder), contextlib.closing(streams.database()) as db:
            schema = "SELECT name,sql FROM sqlite_master ORDER BY name"
            before = db.execute(schema).fetchall()
            self.assertNotIn("core_turns", [name for name, _ in before])
            activity_writes.open_terminal(db, "t", "Ready.", "s", bridge=streams)
            activity_writes.claude_state(db, "t", "s", dict(hook_event_name="PostToolUse"), "Working", "Busy.", False)
            self.assertEqual(db.execute("SELECT state,detail FROM activity").fetchall(), [("Working", "Busy.")])
            self.assertEqual((db.execute(schema).fetchall(), db.execute("PRAGMA user_version").fetchone()), (before, (3,)))


BASH = dict(tool_name="Bash", tool_input={"command": "ls"})
QUESTION = dict(tool_name="AskUserQuestion", tool_input={"questions": [{"question": "Which?"}]})
OWNERS = "core", "python"
MANAGER_ASKS = dict(verdict="ask", summary="A choice.", ask=dict(summary="Manager: pick one."))


class CommandTests(unittest.TestCase):
    """The commands of activity_writes.py while the core owns the tables: with a core that runs, with none, and with one
    that cannot even stand in."""
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        for change in (patch.object(streams, "ROOT", self.root), patch.dict(os.environ, MERIDIAN_HOME=str(self.root))):
            change.start()
            self.addCleanup(change.stop)
        self.db = streams.database()
        self.addCleanup(self.db.close)
        with self.db:
            self.db.execute("INSERT INTO workstream_terminals VALUES ('t','t','claude','Claude')")
            self.db.execute("INSERT INTO activity VALUES ('t','s','Ready','Ready.',NULL)")
        (self.root / "activity-owner").write_text("core\n")
        self.serve()
        self.assertTrue(activity_writes.core_owns(self.db))

    def serve(self):
        core = subprocess.Popen([core_client.program(), "serve"], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def stop():
            core.stdin.close()
            core.wait()
        self.stop = lambda: core.poll() is None and stop()
        self.addCleanup(self.stop)
        end = time.monotonic() + 20
        while not activity_writes.core_owns(self.db) or not (self.root / "core.sock").exists():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)

    def state(self):
        return self.db.execute("SELECT state FROM activity WHERE id='t'").fetchone()[0]

    def ids(self):
        return self.db.execute("SELECT count(*) FROM core_applied").fetchone()[0]

    def closed(self):
        return self.db.execute("SELECT count(*) FROM closed_terminals WHERE id='t'").fetchone()[0]

    def test_a_running_core_applies_it(self):
        activity_writes.close_terminal(self.db, "t")
        self.assertEqual((self.closed(), self.ids()), (1, 1))

    def test_without_a_core_the_binary_applies_it(self):
        self.stop()
        activity_writes.close_terminal(self.db, "t")
        self.assertEqual((self.closed(), self.ids()), (1, 1))
        self.assertEqual(list((self.root / "spool").glob("*")), [])

    def test_a_hook_of_a_session_from_before_the_core_loses_no_event_without_one(self):
        self.stop()
        event = dict(hook_event_name="Notification", session_id="s", message="May I?", notification_type="permission_prompt")
        with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stdout(io.StringIO()):
            streams.hook("t", "s")
        self.assertEqual(self.state(), "Needs you")

    def test_what_nobody_answers_waits_for_the_next_core(self):
        self.stop()
        with patch.object(core_client, "program", return_value=self.root / "missing"), \
                patch.object(activity_writes, "WAIT", 0.2):
            activity_writes.close_terminal(self.db, "t")
        self.assertEqual(self.closed(), 0)
        self.assertEqual(len(list((self.root / "spool").glob("*.json"))), 1)
        self.serve()
        end = time.monotonic() + 20
        while not self.closed() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual((self.closed(), self.ids()), (1, 1))

    def test_what_is_left_beside_a_switch_is_kept_or_given_back(self):
        """The tables become Python's between the look at the owner and the file."""
        folder = self.root / "spool"
        request = dict(id="1-2-3", command="close_terminal", args=dict(key="t"))
        owned = iter((True, False))
        self.assertFalse(core_client.spool(self.root, request, lambda: next(owned)))
        self.assertEqual(list(folder.iterdir()), [])

        def switch():
            """The core has found the file and given it another name, which is then its own."""
            if (folder / "1-2-3.json").exists():
                (folder / "1-2-3.json").rename(folder / "1-2-3.taken.json")
                return False
            return True
        self.assertTrue(core_client.spool(self.root, request, switch))
        self.assertEqual([path.name for path in folder.iterdir()], ["1-2-3.taken.json"])

    def test_what_the_core_takes_while_it_is_given_back_is_only_the_cores(self):
        """On macOS a file can be removed under its old name while the core renames it, and both succeed
        (scripts/probes/spool_take_back.py). Path.unlink does so here every time."""
        folder = self.root / "spool"
        left, taken = folder / "1-2-3.json", folder / "1-2-3.taken.json"
        unlink = Path.unlink

        def beside_the_core(path, missing_ok=False):
            if path == left:
                left.rename(taken)
            else:
                unlink(path, missing_ok=missing_ok)
        owned = iter((True, False))
        with patch.object(Path, "unlink", beside_the_core):
            kept = core_client.spool(self.root, dict(id="1-2-3"), lambda: next(owned))
        self.assertEqual(kept, taken.exists(), "Python and the core both have the command, or neither.")
        self.assertEqual(list(folder.glob("*.partial")), [])

    @contextlib.contextmanager
    def third_look(self, then):
        """Nobody answers, and `then` comes before the third look at the owner: the one that follows the file."""
        self.stop()
        looks, owns = [], activity_writes.core_owns

        def look(db):
            looks.append(None)
            if len(looks) == 3:
                then()
            return owns(db)
        with patch.object(core_client, "program", return_value=self.root / "missing"), \
                patch.object(activity_writes, "WAIT", 0.2), patch.object(activity_writes, "core_owns", look):
            yield
        self.assertGreaterEqual(len(looks), 3)

    def unreadable(self):
        raise sqlite3.OperationalError("database is locked")

    def to_python(self):
        with self.db:
            self.db.execute("UPDATE activity_owner SET owner='python'")

    def left_by_a_killed_core(self, now=("Working", "Claude is continuing."), event=None):
        """An agent's event came just before the core gave the tables back, and that core was killed before it looked into
        the spool again. The terminal shows `now`."""
        if not activity_writes.core_owns(self.db):
            self.start("core")  # The event must come while a core owns the tables, however slow the last case was.
        self.stop()
        with self.db:
            self.db.execute("UPDATE activity SET state=?,detail=? WHERE id='t'", now)
        made = time.time()
        self.start("python")
        event = event or dict(hook_event_name="StopFailure", error_details="It waited.")
        line = dict(version=2, time=made, seconds=0.1, provider="claude", terminal="t", session="s", event=event)
        (self.root / "spool").mkdir(mode=0o700, exist_ok=True)
        (self.root / "spool/1-2.json").write_text(json.dumps(dict(id="1-2", hook=line)))

    def start(self, owner):
        """The next core, which gives the tables back when Python shall own them, or takes them."""
        (self.root / "activity-owner").write_text(owner + "\n")
        if owner == "core":
            return self.serve()
        done = subprocess.run([core_client.program(), "serve"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
        self.assertIn("Python writes the activity tables", done.stderr)
        self.assertFalse(activity_writes.core_owns(self.db))

    def shown_after(self, owner):
        """What the terminal shows once the next core has the event."""
        self.start(owner)
        end = time.monotonic() + 20
        while list((self.root / "spool").iterdir()):
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)
        self.assertEqual(self.ids(), 1)
        self.stop()
        self.db.execute("DELETE FROM core_applied")
        self.db.execute("DELETE FROM core_turns")
        self.db.commit()
        return self.db.execute("SELECT state,detail FROM activity WHERE id='t'").fetchone()

    def hook(self, name, **fields):
        event = dict(hook_event_name=name, session_id="s", **fields)
        with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stdout(io.StringIO()):
            streams.hook("t", "s")

    def test_an_event_that_waited_replaces_no_newer_state_of_pythons(self):
        asks = dict(message="May I?", notification_type="permission_prompt")
        for owner in ("python", "core"):
            with self.subTest(owner=owner):
                self.left_by_a_killed_core()
                self.hook("Notification", **asks)
                self.assertEqual(self.shown_after(owner), ("Needs you", "May I?"))
            with self.subTest(owner=owner, same="words"):
                self.left_by_a_killed_core()
                self.hook("PostToolUse", tool_name="Read", tool_input={}, tool_response="")
                self.assertEqual(self.shown_after(owner), ("Working", "Claude is continuing."))

    def test_an_event_that_waited_counts_when_python_wrote_no_state_meanwhile(self):
        def nothing():
            pass
        for what in (nothing, lambda: self.hook("PreToolUse", tool_name="Read", tool_input={"file_path": "a"}),
                     lambda: self.hook("SubagentStart", agent_id="a", agent_type="Explore"),
                     lambda: self.hook("PostToolUse", agent_id="a", tool_name="Read", tool_input={}, tool_response="")):
            for owner in ("python", "core"):
                with self.subTest(owner=owner, line=what.__code__.co_firstlineno):
                    self.left_by_a_killed_core()
                    what()
                    self.assertEqual(self.shown_after(owner), ("Needs you", "It waited."))

    def test_an_interrupt_that_waited_says_whether_a_queued_prompt_was_taken(self):
        """Its numbers are of the time when it was made, so a prompt that Python has noted since is not taken for one of them."""
        name, since = "claude_queued:t", time.time() - 20
        ready, working = ("Ready", "Turn interrupted."), ("Working", "Claude is working on your request.")
        for reason, waiting, prompts, shown, note in (("permission_denied", 0, 0, ready, None), ("permission_denied", 1, 0, working, None),
                                                      ("stop", 0, 0, ready, None), ("stop", 0, 1, working, 2)):
            for owner in ("python", "core"):
                with self.subTest(owner=owner, reason=reason, waiting=waiting, prompts=prompts):
                    self.left_by_a_killed_core(event=dict(hook_event_name="Interrupt", session_id="s", reason=reason,
                                                          queue=dict(since=since, entered=1, last=since + 1, waiting=waiting, left=None)))
                    with self.db:
                        self.db.execute("INSERT OR REPLACE INTO manager_settings VALUES (?,?)", (name, f"{since!r} 1 {since!r}"))
                    for _ in range(prompts):
                        self.hook("UserPromptSubmit", prompt="Next.")
                    self.assertEqual(self.shown_after(owner), shown)
                    found = self.db.execute("SELECT value FROM manager_settings WHERE key=?", (name,)).fetchone()
                    self.assertEqual(found and found[0].split()[:2], note and [repr(since), str(note)])

    def test_a_refusal_that_waited_leaves_the_note_of_a_later_turn(self):
        """A prompt waits in the turn after the refusal, which Python has seen, so Esc must leave the terminal Working."""
        for owner in ("python", "core"):
            with self.subTest(owner=owner):
                self.left_by_a_killed_core(event=dict(hook_event_name="Interrupt", session_id="s", reason="permission_denied"))
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO manager_settings VALUES ('claude_queued:t','1')")
                for text in ("Next.", "Queued."):
                    self.hook("UserPromptSubmit", prompt=text)
                self.shown_after(owner)
                self.start("python")
                self.hook("Interrupt", reason="stop")
                self.assertEqual(self.state(), "Working")

    def test_a_tool_of_the_interrupted_prompt_ends_nothing_after_a_switch(self):
        """Both owners keep whose prompt the Interrupt ended where the other finds it."""
        ready, working = ("Ready", "Turn interrupted."), ("Working", "Claude is working on your request.")
        for first, then in (("python", "core"), ("core", "python")):
            for prompt, shown in (("p1", ready), ("p2", working)):
                with self.subTest(first=first, prompt=prompt):
                    if activity_writes.core_owns(self.db) != (first == "core"):
                        self.stop()
                        self.start(first)
                    with self.db:
                        self.db.execute("UPDATE activity SET state='Ready',detail='Ready.' WHERE id='t'")
                    self.hook("UserPromptSubmit", prompt="Go.", prompt_id="p1")
                    self.hook("Interrupt", reason="stop", prompt_id="p1")
                    self.assertEqual(self.shown(), ready)
                    self.stop()
                    self.start(then)
                    self.hook("PreToolUse", tool_name="Read", tool_input={"file_path": "a"}, prompt_id=prompt)
                    self.assertEqual(self.shown(), shown)

    def shown(self):
        return self.db.execute("SELECT state,detail FROM activity WHERE id='t'").fetchone()

    def test_a_permission_prompt_stays_shown_when_a_prompt_is_queued_just_after_it(self):
        """The hook of the permission prompt began first and writes last: by the core's own command, and after a switch to it."""
        for switch in (False, True):
            with self.subTest(switch=switch):
                if switch:
                    self.stop()
                    self.start("python")
                with self.db:
                    self.db.execute("UPDATE activity SET state='Ready',detail='Ready.' WHERE id='t'")
                self.hook("UserPromptSubmit", prompt="Go.")
                began = time.time()
                self.hook("UserPromptSubmit", prompt="And this.")
                if switch:
                    self.start("core")
                with patch.dict(os.environ, MERIDIAN_HOOK=f"{began:.6f}-1 {began:.6f} 5"):
                    self.hook("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"})
                self.assertEqual(self.state(), "Needs you")

    @contextlib.contextmanager
    def turn(self, owner, consult=None):
        """A turn of Claude's that runs a tool. consult: how the manager reviews what Claude asks."""
        if activity_writes.core_owns(self.db) != (owner == "core"):
            self.stop()
            self.start(owner)
        with self.db:
            self.db.execute("UPDATE activity SET state='Ready',detail='Ready.' WHERE id='t'")
            self.db.execute("DELETE FROM manager_settings WHERE key GLOB 'claude_*'")
            self.db.execute("DELETE FROM manager_consults")
            self.db.execute("INSERT OR REPLACE INTO manager_settings VALUES ('bot_paused:manager',?)", ("0" if consult else "1",))
        with self.subTest(owner=owner), patch.object(streams.manager.brain, "consult", lambda *_, **__: consult()), \
                patch.object(streams, "streams", lambda **_: []):
            self.hook("UserPromptSubmit", prompt="Go.")
            self.hook("PreToolUse", **BASH)
            yield

    def late(self, began, name, **event):
        """A slow hook, which began then and writes now."""
        with patch.dict(os.environ, MERIDIAN_HOOK=f"{began:.6f}-1 {began:.6f} 5"):
            self.hook(name, **event)

    def test_a_question_stays_shown_when_a_prompt_is_sent_just_after_its_review(self):
        """Claude opens it when the hook ends, and that waits for the manager, which may have put the question in its own words."""
        for verdict, shown in ((None, "Claude is waiting for AskUserQuestion."), (MANAGER_ASKS, "Manager: pick one.")):
            for owner in OWNERS:
                with self.turn(owner, lambda: time.sleep(1.1) or verdict):
                    self.hook("PreToolUse", **QUESTION)
                    self.assertEqual(self.shown(), ("Needs you", shown))
                    self.hook("UserPromptSubmit", prompt="Also this.")
                    self.assertEqual(self.shown(), ("Needs you", shown))

    def test_a_permission_prompt_that_was_open_during_its_review_is_answered_by_a_prompt(self):
        """Claude opens it at once, beside the hook."""
        for verdict in (None, MANAGER_ASKS):
            for owner in OWNERS:
                with self.turn(owner, lambda: time.sleep(1.1) or verdict):
                    self.hook("PermissionRequest", permission_mode="auto", **BASH)
                    self.assertEqual(self.state(), "Needs you")
                    self.hook("UserPromptSubmit", prompt="Also this.")
                    self.assertEqual(self.state(), "Working")

    def test_a_prompt_well_after_the_managers_question_says_that_it_is_answered(self):
        for owner in OWNERS:
            with self.turn(owner, lambda: MANAGER_ASKS):
                self.hook("PreToolUse", **QUESTION)
                time.sleep(1.1)
                self.hook("UserPromptSubmit", prompt="Also this.")
                self.assertEqual(self.state(), "Working")

    def test_esc_in_a_command_that_the_manager_left_to_the_owner(self):
        for owner in OWNERS:
            with self.turn(owner, lambda: MANAGER_ASKS):
                self.hook("UserPromptSubmit", prompt="Also this.")
                self.hook("PermissionRequest", permission_mode="auto", **BASH)
                self.assertEqual(self.shown(), ("Needs you", "Manager: pick one."))
                self.hook("Interrupt", reason="stop")
                self.assertEqual(self.state(), "Working")

    def test_a_question_whose_review_esc_ends_is_not_shown(self):
        """A prompt is queued, and Claude ends the hook that waits for the manager."""
        def killed():
            self.hook("UserPromptSubmit", prompt="Also this.")
            self.hook("Interrupt", reason="stop")
            raise RuntimeError("Interrupted by signal 15.")
        for owner in OWNERS:
            with self.turn(owner, killed):
                self.hook("PreToolUse", **QUESTION)
                self.assertEqual(self.state(), "Working")

    def test_what_was_asked_before_esc_or_a_restart_stays_late(self):
        """Also when a prompt was queued in that turn, before or just after Claude asked."""
        for just in (False, True):
            for owner in OWNERS:
                with self.turn(owner):
                    if just:
                        self.hook("PermissionRequest", **BASH)
                    self.hook("UserPromptSubmit", prompt="Also this.")
                    began = time.time()
                    time.sleep(0.01)
                    self.hook("Interrupt", reason="stop")
                    self.late(began, "Notification", notification_type="permission_prompt", message="Claude needs your permission.")
                    self.late(began, "PermissionRequest", **BASH)
                    self.assertEqual(self.state(), "Working", just)
                    self.hook("PermissionRequest", **BASH)  # But the next one is shown.
                    self.assertEqual(self.state(), "Needs you")
        for owner in OWNERS:
            with self.turn(owner):
                began = time.time()
                self.hook("UserPromptSubmit", prompt="Also this.")
                activity_writes.open_terminal(self.db, "t", "Opening Claude Code.", "s", bridge=streams)
                self.late(began, "PermissionRequest", **BASH)
                self.assertEqual(self.shown(), ("Ready", "Opening Claude Code."))

    def test_a_prompt_just_after_a_no_whose_hook_it_overtakes(self):
        for owner in OWNERS:
            with self.turn(owner):
                self.hook("PermissionRequest", **BASH)
                began = time.time()
                time.sleep(0.01)
                self.hook("UserPromptSubmit", prompt="New.")
                self.late(began, "Interrupt", reason="permission_denied")
                self.assertEqual(self.state(), "Working")

    def test_esc_in_another_session_changes_nothing(self):
        for owner in OWNERS:
            with self.turn(owner):
                self.hook("UserPromptSubmit", prompt="Also this.")
                self.hook("PermissionRequest", **BASH)
                event = dict(hook_event_name="Interrupt", session_id="old", reason="stop")
                with patch.object(sys, "stdin", io.StringIO(json.dumps(event))), contextlib.redirect_stdout(io.StringIO()):
                    streams.hook("t", "old")
                self.assertEqual(self.state(), "Needs you")

    def test_the_end_of_a_turn_does_not_end_the_one_that_began_in_pythons_time(self):
        """The hook of the Stop began before the core gave the tables back, and it writes when the next core has them."""
        for after in (dict(name="UserPromptSubmit", prompt="Next."), dict(name="Interrupt", reason="stop")):
            with self.subTest(after=after):
                began = time.time()
                self.stop()
                self.start("python")
                self.hook(**after)
                shown = self.db.execute("SELECT state,detail FROM activity WHERE id='t'").fetchone()
                self.start("core")
                with patch.dict(os.environ, MERIDIAN_HOOK=f"{began:.6f}-1 {began:.6f} 5"), activity_writes.handling("t"):
                    activity_writes.claude_state(self.db, "t", "s", dict(hook_event_name="Stop"), "Review", "Done.", False)
                self.assertEqual(self.db.execute("SELECT state,detail FROM activity WHERE id='t'").fetchone(), shown)

    def test_python_notes_the_time_of_a_state_it_writes_as_the_core_does(self):
        self.stop()
        self.start("python")
        db, writes = self.db, activity_writes
        with db:
            for key, provider in (("o", "opencode"), ("a", "agy"), ("c", "codex")):
                db.execute("INSERT INTO workstream_terminals VALUES (?,?,?,'Title')", (key, key, provider))
                db.execute("INSERT INTO activity VALUES (?,'s','Working','Busy.',NULL)", (key,))
            db.execute("INSERT INTO manager_settings VALUES ('opencode_launch:o','launch')")
            db.execute("INSERT INTO agy_terminals (id,launch,pid,turns) VALUES ('a','launch',1,0)")
            db.execute("UPDATE activity SET state='Working',detail='Busy.' WHERE id='t'")
            db.execute("INSERT INTO activity VALUES ('gone','s','Working','Busy.',NULL)")
            db.execute("DELETE FROM core_turns")

        def claude(name, session="s", state="Working", **fields):
            return lambda: writes.claude_state(db, "t", session, dict(hook_event_name=name, **fields), state, "Busy.", False)

        def agy(name, **fields):
            event = dict(conversationId="s", hookEventName=name, **fields)
            return lambda: writes.agy_event(db, "a", "launch", 1, event, "a tool", None, True)

        def tool(name, **fields):
            return lambda: writes.claude_tool(db, "t", "s", dict(hook_event_name=name, **fields), None)
        turn = "turn"  # It began, or the owner ended it.
        for noted, key, what in (
                (turn, "t", tool("UserPromptSubmit")),
                (turn, "t", tool("Interrupt", reason="permission_denied")),
                (False, "t", tool("Interrupt", reason="stop", agent_id="a")),
                (False, "t", tool("Stop")),
                (True, "t", claude("PostToolUse")),  # The same words as before.
                (False, "t", claude("PostToolUse", session="another")),
                (False, "t", claude("SessionStart", source="compact", state="Ready")),
                (False, "t", lambda: writes.claude_tool(db, "t", "s", dict(hook_event_name="PreToolUse"), "Reading a")),
                (False, "t", lambda: writes.subagent(db, "t", "s", dict(hook_event_name="SubagentStart", agent_id="a"))),
                (False, "t", lambda: writes.agent_session(db, "t", "s", "transcript")),
                (False, "t", lambda: writes.close_terminal(db, "t")),
                (True, "t", lambda: writes.reviewing(db, "t", "s", "Meridian is looking.", bridge=streams)),
                (True, "o", lambda: writes.opencode_state(db, "o", "s", "launch", "Working", "Busy.", False)),
                (True, "a", agy("PostToolUse")),
                (False, "a", agy("PreInvocation", invocationNum=1)),
                (turn, "a", agy("PreInvocation", invocationNum=0)),
                (turn, "o", lambda: writes.open_terminal(db, "o", "Ready.", "s", bridge=streams)),
                (turn, "o", lambda: writes.open_terminal(db, "o", "Ready.", "s", keep=True, bridge=streams)),
                (turn, "c", lambda: writes.to_shell(db, "c", bridge=streams)),
                # The core notes none for these. What Python wrote is newer than what waited all the same.
                (True, "gone", lambda: writes.vanished(db, [("gone", "s", None)], contextlib.nullcontext, bridge=streams)),
                (True, "r", lambda: writes.open_reviewer(db, "r", "t", "codex", "Codex", bridge=streams)),
                (True, "o", lambda: writes.opencode_started(db, "o", "s", "Ready", bridge=streams)),
                (True, "c", lambda: writes.codex_state(db, "c", "s", "Working", "Busy.", False, bridge=streams))):
            with self.subTest(line=what.__code__.co_firstlineno, key=key, noted=noted):
                before = time.time()
                what()
                rows = db.execute("SELECT * FROM core_turns").fetchall()
                self.assertEqual([row[0] for row in rows], [key] if noted else [])
                for _, began, shown in rows:
                    self.assertAlmostEqual(began, before if noted == turn else 0, delta=5)
                    self.assertAlmostEqual(shown, before, delta=5)
                    self.assertGreaterEqual(shown, before - 0.001)  # SQLite's clock has milliseconds.
                with db:
                    db.execute("DELETE FROM core_turns")

    def test_the_note_is_there_only_with_the_state_and_keeps_when_the_turn_began(self):
        self.stop()
        self.start("python")
        with self.db:
            self.db.execute("DELETE FROM core_turns")
            self.db.execute("INSERT INTO core_turns VALUES ('t',5,6)")
        event = dict(hook_event_name="StopFailure")

        def rows():
            with contextlib.closing(sqlite3.connect(self.root / "activity.sqlite")) as other:
                return (other.execute("SELECT detail FROM activity WHERE id='t'").fetchone()[0],
                        *other.execute("SELECT began,shown>6 FROM core_turns").fetchone())
        with patch.object(activity_writes, "record_error", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            activity_writes.claude_state(self.db, "t", "s", event, "Needs you", "Failed.", False)
        self.assertEqual(rows(), ("Ready.", 5, 0))
        activity_writes.claude_state(self.db, "t", "s", event, "Needs you", "Failed.", False)
        self.assertEqual(rows(), ("Failed.", 5, 1))

    def test_a_command_is_the_cores_when_the_owner_cannot_be_read_after_it_was_left(self):
        with self.third_look(self.unreadable):
            activity_writes.close_terminal(self.db, "t")
        left, = (self.root / "spool").iterdir()
        self.assertEqual((left.suffix, left.stat().st_mode & 0o777), (".json", 0o600))
        self.assertEqual(self.closed(), 0)
        self.serve()
        end = time.monotonic() + 20
        while not self.closed() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual((self.closed(), self.ids()), (1, 1))

    def test_python_applies_a_command_that_it_took_back(self):
        with self.third_look(self.to_python):
            self.assertTrue(activity_writes.close_terminal(self.db, "t"))
        self.assertEqual((self.closed(), self.ids()), (1, 0))
        self.assertEqual(list((self.root / "spool").iterdir()), [])

    def test_the_line_of_an_event_is_the_cores_or_pythons(self):
        for then, cores in ((self.unreadable, True), (self.to_python, False)):
            with self.subTest(cores=cores), self.third_look(then):
                self.assertEqual(activity_writes.log_began(self.root, "1-2", {}, {}), cores)
                self.assertEqual(len(list((self.root / "spool").iterdir())), cores)
                (self.root / "spool/1-2.json").unlink(missing_ok=True)

    def test_nothing_is_left_when_the_owner_cannot_be_read_before(self):
        with self.assertRaises(sqlite3.OperationalError):
            core_client.spool(self.root, dict(id="1-2-3"), Mock(side_effect=sqlite3.OperationalError("database is locked")))
        self.assertEqual(list((self.root / "spool").glob("*")), [])

    def test_nobody_waits_for_a_lock_of_the_spool(self):
        (self.root / "spool").mkdir(exist_ok=True)
        lock = os.open(self.root / "spool", os.O_RDONLY)
        self.addCleanup(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX)
        started = time.monotonic()
        self.assertTrue(core_client.spool(self.root, dict(id="1-2-3"), lambda: True))
        self.assertLess(time.monotonic() - started, 0.5)

    def test_what_the_core_cannot_take_ends_no_agent_and_leaves_a_trace(self):
        """Antigravity runs under Meridian, which looks at it twice a second."""
        agent = Mock(pid=7, returncode=0, **{"poll.side_effect": [None, None, None, 0, 0, 0]})
        failing = Mock(side_effect=[OSError("The spool is full."), ValueError("private"), (0, None)])
        with patch.object(agy_session.subprocess, "Popen", return_value=agent), \
                patch.object(agy_session.signal, "signal"), patch.object(agy_session.time, "sleep"), \
                patch.object(activity_writes, "agy_started"), \
                patch.object(activity_writes, "agy_pid", side_effect=OSError("The spool is full.")), \
                patch.object(agy_session, "watch", failing), patch.object(activity_writes.trace, "record") as record:
            agy_session.run("t", self.db, "/usr/bin/python3", "streams.py", bridge=streams)
        agent.terminate.assert_not_called()
        self.assertEqual(failing.call_count, 3)
        said = [call.args[0] for call in record.call_args_list if "failed" in call.args[0]]
        self.assertEqual(said, ["noting Antigravity's process failed type=OSError", "looking at Antigravity failed type=OSError",
                                "looking at Antigravity failed type=ValueError"])

    def test_codex_goes_on_without_the_line_about_its_session(self):
        tui = Mock(pid=7, **{"poll.side_effect": [None, None, 0, 0, 0]})
        server = Mock(pid=8, **{"poll.return_value": None})
        with patch.object(codex_session.subprocess, "Popen", side_effect=[server, tui]), \
                patch.object(codex_session, "endpoint", return_value=Mock()), patch.object(codex_session.signal, "signal"), \
                patch.object(codex_session, "server_command"), patch.object(codex_session, "tui_command"), \
                patch.object(codex_session, "Client", side_effect=OSError("No socket.")), patch.object(codex_session.time, "sleep"), \
                patch.object(activity_writes, "codex_waiting", side_effect=[OSError("The spool is full."), ValueError("private")]), \
                patch.object(activity_writes.trace, "record") as record:
            codex_session.run("t", self.db, self.root, None, None, bridge=streams)
        tui.terminate.assert_not_called()
        said = [call.args[0] for call in record.call_args_list if "failed" in call.args[0]]
        self.assertEqual(said, ["showing that Codex does not answer failed type=OSError",
                                "showing that Codex does not answer failed type=ValueError"])


if __name__ == "__main__":
    unittest.main()
